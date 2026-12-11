"""The Discord Gateway WebSocket: connect, identify or resume, heartbeat, dispatch.

``_gateway_loop`` keeps one connection up, resuming the session and backing off its
reconnects; ``_run_connection`` runs hello, identify or resume and the read loop; and
the op-1 heartbeat loop recycles a connection whose acknowledgement went missing.
``_on_dispatch`` normalizes ``READY``, ``RESUMED``, ``MESSAGE_CREATE`` and
``INTERACTION_CREATE`` into :class:`DiscordInbound` and :class:`DiscordInteraction`
records and runs each handler in a task of its own. Each function whose first parameter
is ``self`` is bound as the ``DiscordClient`` attribute of the same name, so
``self.<name>(...)`` calls and patches reach it like a method; the state stays on the
client. New Gateway work goes here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import aiohttp

from kiro_crew.discord.client_rest import _coerce_float

if TYPE_CHECKING:
    from kiro_crew.discord.client import DiscordClient

logger = logging.getLogger("kiro_crew.discord.client")


_GATEWAY_URL = "wss://gateway.discord.gg/?v=10&encoding=json"

# Transport-level WS ping interval (seconds), a second liveness layer under the
# op-1 heartbeat: op-1 proves the Discord session, the aiohttp ping proves the
# TCP path. Without it a NAT-evicted half-open socket blocks dispatch forever
# while REST keeps working. 60s exceeds Discord's ~41s heartbeat and tolerates a
# briefly stalled loop without false pong timeouts.
_WS_HEARTBEAT_SECS = 60.0

# A Gateway connection must live at least this long for its close to count as
# "healthy" and reset the reconnect backoff; a shorter one stays on the backoff
# curve so a repeating clean close cannot hot-loop. Mirrors WebexClient and
# WeComClient, which carry the same guard for the same reason.
_MIN_HEALTHY_CONN_SECS = 5.0

# Reconnects in a row with no READY or RESUMED after which a resume is given up
# for a fresh IDENTIFY on the main gateway URL (see ``_gateway_loop``). Seven puts
# the fallback past the backoff cap, about two minutes in, so a short local outage
# still resumes and gets its missed events replayed.
# shortcut: a fixed count, not configurable; make it a setting only if asked.
_RESUME_FAILURES_BEFORE_IDENTIFY = 7

# Close code for every close that means "reconnect and resume". Discord ends
# the session on a 1000 or 1001 close, so the RESUME that follows fails and the
# events sent in the gap are lost. Any other code keeps the session resumable;
# 4000 is Discord's own "unknown error, reconnect" code, which the close-code
# classification in ``_run_connection`` treats as recoverable. A real shutdown
# (``DiscordClient.close``) keeps aiohttp's default 1000 on purpose.
_RESUME_CLOSE_CODE = 4000

# Bounds on HELLO's ``heartbeat_interval`` (seconds). Discord sends 41.25s; the
# value goes straight to ``asyncio.sleep``, where NaN never returns and zero or a
# negative spins the loop, so a value that is missing, non-finite or not positive
# falls back to Discord's documented interval, and the rest is clamped.
_DEFAULT_HEARTBEAT_SECS = 41.25
_MIN_HEARTBEAT_SECS = 1.0
_MAX_HEARTBEAT_SECS = 300.0


# Gateway opcodes.
_OP_DISPATCH = 0
_OP_HEARTBEAT = 1
_OP_IDENTIFY = 2
_OP_RESUME = 6
_OP_RECONNECT = 7
_OP_INVALID_SESSION = 9
_OP_HELLO = 10
_OP_HEARTBEAT_ACK = 11

# Interaction types / callback types.
_INTERACTION_APPLICATION_COMMAND = 2
_INTERACTION_MESSAGE_COMPONENT = 3
_INTERACTION_AUTOCOMPLETE = 4


#: Interaction types this client normalizes and forwards. Anything else is
#: dropped at the dispatch boundary rather than handed on as a half-filled
#: record — a modal submit needs its own response shape within Discord's
#: 3-second callback deadline, and a handler that received one without knowing
#: how to answer it would leave the user's client spinning. An autocomplete
#: request is forwarded: the dispatcher answers it with its own callback type
#: before any other gate runs (``transport_dispatch_interactions``).
_HANDLED_INTERACTIONS = frozenset(
    {_INTERACTION_APPLICATION_COMMAND, _INTERACTION_MESSAGE_COMPONENT, _INTERACTION_AUTOCOMPLETE}
)


@dataclass
class DiscordInbound:
    """Normalized inbound message from a MESSAGE_CREATE dispatch."""

    channel_id: str
    user_id: str
    username: str = ""
    text: str = ""
    message_id: str = ""
    guild_id: str = ""  # empty string == DM channel
    is_bot: bool = False
    attachments: list[dict[str, Any]] = field(default_factory=list)
    #: Id of the message this one REPLIES to, or "". With the channel id it names
    #: a bridged note an ``approve`` / ``deny`` reply answers (notifications, B4g).
    reply_to_message_id: str = ""


def _reply_message_id(d: dict[str, Any]) -> str:
    """The id of the message a REPLY (type 19) quotes, or "", read defensively."""
    if d.get("type", 0) != 19:
        return ""
    ref = d.get("message_reference")
    raw = ref.get("message_id") if isinstance(ref, dict) else None
    return raw if isinstance(raw, str) and raw.isdigit() else ""


#: Application-command type of a message command (right-click a message -> Apps).
_COMMAND_TYPE_MESSAGE = 3


@dataclass(frozen=True)
class DiscordTargetMessage:
    """The message a message command was run on, as Discord resolved it.

    Anyone can have written it: another member, a bot or a webhook. So it is
    data for a turn, never a command, and only its text and counts are kept:
    the attachments themselves are never read.
    """

    message_id: str
    author_id: str = ""
    author_is_bot: bool = False
    from_webhook: bool = False
    text: str = ""
    attachment_count: int = 0
    embed_count: int = 0


def _snowflake(raw: Any) -> str:
    """*raw* when it is a Discord id (digits only), else ""."""
    return raw if isinstance(raw, str) and raw.isdigit() else ""


def _target_message(data: dict[str, Any]) -> DiscordTargetMessage | None:
    """A message command's target from ``data.resolved.messages``, or None."""
    target_id = _snowflake(data.get("target_id"))
    resolved = data.get("resolved")
    messages = resolved.get("messages") if isinstance(resolved, dict) else None
    raw = messages.get(target_id) if target_id and isinstance(messages, dict) else None
    if not isinstance(raw, dict):
        return None
    author = raw.get("author")
    author = author if isinstance(author, dict) else {}
    content = raw.get("content")
    attachments = raw.get("attachments")
    embeds = raw.get("embeds")
    return DiscordTargetMessage(
        message_id=target_id,
        author_id=_snowflake(author.get("id")),
        author_is_bot=author.get("bot") is True,
        from_webhook=bool(_snowflake(raw.get("webhook_id"))),
        text=content if isinstance(content, str) else "",
        attachment_count=len(attachments) if isinstance(attachments, list) else 0,
        embed_count=len(embeds) if isinstance(embeds, list) else 0,
    )


@dataclass
class DiscordInteraction:
    """Normalized INTERACTION_CREATE dispatch — a button press or a command.

    One record covers both because everything the dispatcher needs first
    (identity, channel, guild, and the ack it owes Discord within ~3s) is shared;
    ``kind`` selects which of the two payload halves is populated.
    """

    interaction_id: str
    interaction_token: str
    channel_id: str
    user_id: str
    message_id: str
    custom_id: str = ""
    label: str = ""  # button text, recovered from the message's components
    guild_id: str = ""  # empty string == DM channel
    username: str = ""
    #: Discord interaction type — ``2`` application command, ``3`` message
    #: component, ``4`` autocomplete. Defaults to the component type so the pre-existing button
    #: call sites (and the tests that construct this directly) keep their
    #: meaning without naming it.
    kind: int = _INTERACTION_MESSAGE_COMPONENT
    #: Application-command name (``kind == 2`` only), without a leading slash.
    command_name: str = ""
    #: Top-level command options as ``{name: value}``, values stringified.
    #: Discord types them, but every command here takes free text or nothing,
    #: and one shape keeps the parser shared with the ``!`` text commands.
    options: dict[str, str] = field(default_factory=dict)
    #: The option the user is typing into (``kind == 4`` only), or "". Its
    #: partial text is that option's entry in ``options``.
    focused_option: str = ""
    #: The values a string-select press picked (``kind == 3`` only), in Discord's
    #: order, or empty for a button. Data the dispatcher checks against what the
    #: menu offered (``renderer_components.take_option_select``), never text.
    values: list[str] = field(default_factory=list)
    #: Application-command type (``kind == 2`` only): ``1`` a slash command,
    #: ``3`` a message command; ``0`` for anything else.
    command_type: int = 0
    #: The message a message command was run on, or None.
    target: DiscordTargetMessage | None = None

    @property
    def is_command(self) -> bool:
        """True for an application command invocation: a slash or a message command."""
        return self.kind == _INTERACTION_APPLICATION_COMMAND

    @property
    def is_message_command(self) -> bool:
        """True for a message command (right-click a message -> Apps)."""
        return self.is_command and self.command_type == _COMMAND_TYPE_MESSAGE

    @property
    def is_autocomplete(self) -> bool:
        """True for a type-ahead request on a slash command's option."""
        return self.kind == _INTERACTION_AUTOCOMPLETE


async def _gateway_loop(self: DiscordClient) -> None:
    """Persistent Gateway connection with resume + exponential backoff."""
    attempt = 0
    while not self._closed:
        started = time.monotonic()
        reason: str | None = None
        try:
            await self._run_connection()
        except asyncio.CancelledError:
            break
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            if self._closed:
                break
            # Log only the exception type — never the token.
            reason = type(exc).__name__
        except Exception:
            if self._closed:
                break
            logger.exception("Discord gateway unexpected error")
            # Flat, not on the curve: an unexpected exception is a code
            # fault rather than a network condition, and its retry cadence
            # is pinned separately.
            await asyncio.sleep(5.0)
            continue
        finally:
            self._stop_heartbeat()
        if self._closed:
            break
        if reason is None:
            # A clean close reconnects promptly — that is what an op-7
            # RECONNECT asks for — but only when the connection actually
            # lived a while. A connect->immediate-clean-close (a proxy
            # terminating the upgrade, a server-side condition that
            # persists) would otherwise spin with ZERO delay: resetting
            # `attempt` on every pass would leave the backoff curve
            # unreachable from this path, with nothing bounding the rate.
            # Discord bans an identity for 10 minutes after 10,000 invalid
            # requests, so an unbounded loop costs the channel, not just CPU.
            if time.monotonic() - started >= _MIN_HEALTHY_CONN_SECS:
                attempt = 0
                continue
            reason = "gateway closed the connection immediately"
        attempt += 1
        # Counted apart from ``attempt``: a READY or RESUMED resets it, so only
        # reconnects that never got a session back count toward giving up.
        self._failures_since_session += 1
        if self._failures_since_session >= _RESUME_FAILURES_BEFORE_IDENTIFY and self._session_id:
            # Session state is otherwise cleared only by a close code or an op 9,
            # and both need a socket that connected. When the regional resume
            # host itself is unreachable (a proxy allow-list, a regional outage)
            # nothing would ever clear it, so every retry would go to the same
            # dead URL and inbound would stop until a restart. Give up the
            # replay and identify fresh on the main gateway instead.
            logger.warning("Discord gateway resume keeps failing; identifying fresh")
            self._session_id = ""
            self._seq = None
        # The exponent is capped before the power is taken: past 1,024 failures
        # ``2 ** (attempt - 1)`` does not fit a float, and the OverflowError
        # would end this loop.
        delay = min(1.0 * (2 ** min(attempt - 1, 16)), 60.0) + random.random()
        logger.warning("Discord gateway disconnected (%s), reconnect in %.1fs", reason, delay)
        await asyncio.sleep(delay)


async def _run_connection(self: DiscordClient) -> None:
    """One Gateway connection: hello -> identify/resume -> dispatch loop."""
    session = await self._ensure_session()
    url = self._resume_url if (self._session_id and self._resume_url) else _GATEWAY_URL
    ws: Any = None
    try:
        async with session.ws_connect(
            url, proxy=self._proxy_for(url), heartbeat=_WS_HEARTBEAT_SECS, max_msg_size=0
        ) as ws:
            self._ws = ws
            try:
                async for raw in ws:
                    if raw.type in (
                        aiohttp.WSMsgType.CLOSED,
                        aiohttp.WSMsgType.CLOSE,
                        aiohttp.WSMsgType.ERROR,
                    ):
                        break
                    if raw.type != aiohttp.WSMsgType.TEXT:
                        continue
                    # One bad frame costs that frame, not the connection:
                    # escaping here would land in _gateway_loop's catch-all
                    # and reconnect. Log metadata only, never the body.
                    try:
                        frame = json.loads(raw.data)
                    except json.JSONDecodeError:
                        frame = None
                    if not isinstance(frame, dict):
                        logger.warning(
                            "Discord gateway: dropping non-object frame (%d bytes)",
                            len(raw.data),
                        )
                        continue
                    await self._handle_frame(ws, frame)
            finally:
                self._ws = None
                # A close another task started (the heartbeat's 4000) only marks the
                # socket closing; leaving the ``async with`` would then send aiohttp's
                # default 1000 first, which ends the Discord session. Send the resume
                # code from here. ``close()`` and ``reconnect()`` stop the heartbeat
                # before they close, so their deliberate 1000 is left alone.
                if self._hb_task is not None and not self._closed and not ws.closed:
                    try:
                        await ws.close(code=_RESUME_CLOSE_CODE)
                    except Exception:
                        logger.debug("Discord gateway: resume close failed", exc_info=True)
        # Clean close only: classify the close code (4004 etc. surfaces
        # via ws.close_code). An exception path skips this block and gets
        # its log line from the gateway loop's reconnect handler instead.
        code = ws.close_code or 0
        if code in (4004, 4010, 4011, 4012, 4013, 4014):
            # Non-recoverable (bad token / bad intents). Stop rather than
            # hammering the gateway forever; the failure is already logged.
            logger.error(
                "Discord gateway closed with non-recoverable code %s — "
                "check the bot token and intents. Channel stopped.",
                code,
            )
            self._closed = True
            self.fatal_error = f"gateway close {code} (check bot token/intents)"
            self._notify_state(False, self.fatal_error)
        elif code in (4007, 4009):
            # Invalid seq / session timed out — must re-identify from scratch.
            self._session_id = ""
            self._seq = None
        if not self._closed:
            # Every connection end is WARNING-visible: the default log
            # level hides INFO, and an unlogged silent reconnect loop is
            # indistinguishable from a dead channel when diagnosing
            # "Discord stopped responding".
            logger.warning(
                "Discord gateway connection ended (close code %s) — reconnecting",
                code or "none",
            )
    finally:
        # Runs on clean closes AND exception escapes (a send raising
        # mid-dispatch would otherwise skip this): the READY flag and the
        # dashboard badge must never keep asserting a connection that no
        # longer exists. The 4004 branch sets _closed before its own
        # fatal notify, so this cannot overwrite that reason; deliberate
        # close() also sets _closed and is skipped the same way.
        self.ready.clear()
        if not self._closed:
            close_code = ws.close_code if ws is not None else None
            self._notify_state(False, f"reconnecting (close {close_code or 'none'})")


def _heartbeat_interval_secs(hello: Any) -> float:
    """HELLO's ``heartbeat_interval`` (milliseconds) as a bounded sleep in seconds."""
    raw = hello.get("heartbeat_interval") if isinstance(hello, dict) else None
    millis = _coerce_float(raw)
    if millis is None or millis <= 0:
        return _DEFAULT_HEARTBEAT_SECS
    return min(max(millis / 1000.0, _MIN_HEARTBEAT_SECS), _MAX_HEARTBEAT_SECS)


async def _handle_frame(self: DiscordClient, ws: Any, frame: dict) -> None:
    op = frame.get("op")
    if frame.get("s") is not None:
        self._seq = frame["s"]
    if op == _OP_HELLO:
        self._start_heartbeat(ws, _heartbeat_interval_secs(frame.get("d")))
        if self._session_id and self._resume_url:
            await ws.send_json(
                {
                    "op": _OP_RESUME,
                    "d": {
                        "token": self._token,
                        "session_id": self._session_id,
                        "seq": self._seq or 0,
                    },
                }
            )
        else:
            await self._identify(ws)
    elif op == _OP_HEARTBEAT:
        await ws.send_json({"op": _OP_HEARTBEAT, "d": self._seq})
    elif op == _OP_HEARTBEAT_ACK:
        self._hb_acked = True
    elif op == _OP_RECONNECT:
        await ws.close(code=_RESUME_CLOSE_CODE)
    elif op == _OP_INVALID_SESSION:
        if not frame.get("d"):
            self._session_id = ""
            self._seq = None
        await asyncio.sleep(1.0 + random.random() * 4.0)  # per docs
        await ws.close(code=_RESUME_CLOSE_CODE)
    elif op == _OP_DISPATCH:
        self._on_dispatch(frame.get("t") or "", frame.get("d") or {})


async def _identify(self: DiscordClient, ws: Any) -> None:
    await ws.send_json(
        {
            "op": _OP_IDENTIFY,
            "d": {
                "token": self._token,
                "intents": self._intents,
                "properties": {
                    "os": "linux",
                    "browser": "kirocrew",
                    "device": "kirocrew",
                },
            },
        }
    )


def _start_heartbeat(self: DiscordClient, ws: Any, interval: float) -> None:
    self._stop_heartbeat()
    self._hb_acked = True
    self._hb_task = asyncio.create_task(self._heartbeat_loop(ws, interval))


def _stop_heartbeat(self: DiscordClient) -> None:
    task, self._hb_task = self._hb_task, None
    if task is not None and not task.done():
        task.cancel()


async def _heartbeat_loop(self: DiscordClient, ws: Any, interval: float) -> None:
    """Heartbeat at the server's interval; a missed ack forces a reconnect
    (close -> the gateway loop resumes the session)."""
    try:
        await asyncio.sleep(interval * random.random())  # jitter per docs
        while not self._closed and not ws.closed:
            if not self._hb_acked:
                logger.warning("Discord gateway heartbeat not acked — reconnecting")
                await ws.close(code=_RESUME_CLOSE_CODE)
                return
            self._hb_acked = False
            await ws.send_json({"op": _OP_HEARTBEAT, "d": self._seq})
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        pass
    except Exception:
        # This task is the only sender of Discord's mandatory op-1
        # heartbeat: if it dies and the connection stays up, the server
        # eventually drops the session and — behind NAT, where the close
        # frame can be lost — the dispatch loop blocks on a half-open
        # socket with heartbeats gone. Close the socket so the gateway
        # loop reconnects instead of carrying a heartbeat-less connection.
        logger.warning("Discord heartbeat loop failed — recycling connection", exc_info=True)
        try:
            await ws.close(code=_RESUME_CLOSE_CODE)
        except Exception:
            logger.debug("Discord heartbeat close failed", exc_info=True)


def _on_dispatch(self: DiscordClient, event: str, d: dict) -> None:
    if event == "READY":
        self._session_id = d.get("session_id", "")
        self._resume_url = d.get("resume_gateway_url", "")
        if self._resume_url and "?" not in self._resume_url:
            self._resume_url += "/?v=10&encoding=json"
        self.bot_user_id = str((d.get("user") or {}).get("id", ""))
        # READY carries the application object, so the id needed to register
        # application commands arrives without a second REST call — and it
        # is kept as a STRING because a snowflake exceeds 2^53 and would
        # lose precision as a float on any round-trip through JSON.
        self.application_id = str((d.get("application") or {}).get("id", "") or "")
        logger.info("Discord gateway READY (bot user %s)", self.bot_user_id)
        self._failures_since_session = 0
        self.ready.set()
        self._notify_state(True, "")
        return
    if event == "RESUMED":
        logger.info("Discord gateway session resumed")
        self._failures_since_session = 0
        self.ready.set()
        self._notify_state(True, "")
        return
    if event == "MESSAGE_CREATE":
        # Only a person's own message (DEFAULT 0, REPLY 19) is a prompt. A system
        # notice also arrives as MESSAGE_CREATE and some carry text in
        # ``content`` -- a thread rename (4) its new name, a thread start (18)
        # its title -- authored by the person who acted, so no author check
        # would stop it from running as a turn.
        if d.get("type", 0) not in (0, 19):
            return
        author = d.get("author") or {}
        inbound = DiscordInbound(
            channel_id=str(d.get("channel_id", "")),
            user_id=str(author.get("id", "")),
            username=author.get("username", ""),
            text=d.get("content", ""),
            message_id=str(d.get("id", "")),
            guild_id=str(d.get("guild_id", "") or ""),
            is_bot=bool(author.get("bot", False)),
            attachments=[
                attachment
                for attachment in (d.get("attachments") or [])
                if isinstance(attachment, dict)
            ],
            reply_to_message_id=_reply_message_id(d),
        )
        if inbound.is_bot or inbound.user_id == self.bot_user_id:
            return  # never respond to bots (incl. ourselves) — loop guard
        task = asyncio.create_task(self._invoke_message(inbound))
        self._handler_tasks.add(task)
        task.add_done_callback(self._handler_tasks.discard)
        return
    if event == "INTERACTION_CREATE":
        kind = d.get("type")
        if kind not in _HANDLED_INTERACTIONS:
            return
        data = d.get("data") or {}
        msg = d.get("message") or {}
        user = d.get("user") or (d.get("member") or {}).get("user") or {}
        custom_id = data.get("custom_id", "")
        interaction = DiscordInteraction(
            interaction_id=str(d.get("id", "")),
            interaction_token=d.get("token", ""),
            channel_id=str(d.get("channel_id", "")),
            user_id=str(user.get("id", "")),
            message_id=str(msg.get("id", "")),
            custom_id=custom_id,
            label=_find_button_label(msg.get("components") or [], custom_id),
            guild_id=str(d.get("guild_id", "") or ""),
            username=user.get("username", ""),
            kind=int(kind),
            command_name=str(data.get("name", "") or "").lower(),
            options=_command_options(data.get("options")),
            focused_option=_focused_option(data.get("options")),
            values=_select_values(data.get("values")),
            # A component's ``data.type`` is its component type, so it is read
            # only on a command.
            command_type=(
                data["type"]
                if kind == _INTERACTION_APPLICATION_COMMAND and type(data.get("type")) is int
                else 0
            ),
            target=(
                _target_message(data)
                if kind == _INTERACTION_APPLICATION_COMMAND
                and data.get("type") == _COMMAND_TYPE_MESSAGE
                else None
            ),
        )
        task = asyncio.create_task(self._invoke_interaction(interaction))
        self._handler_tasks.add(task)
        task.add_done_callback(self._handler_tasks.discard)


async def _invoke_message(self: DiscordClient, inbound: DiscordInbound) -> None:
    if self._on_message is None:
        return
    try:
        await self._on_message(inbound)
    except Exception:
        logger.exception("Discord on_message handler raised for user=%s", inbound.user_id)


async def _invoke_interaction(self: DiscordClient, interaction: DiscordInteraction) -> None:
    if self._on_interaction:
        try:
            await self._on_interaction(interaction)
        except Exception:
            logger.exception("Discord on_interaction handler raised")


def _command_options(raw: Any) -> dict[str, str]:
    """Flatten an application command's top-level options to ``{name: value}``.

    Only the top level is read: every command registered here is flat, so a
    nested SUB_COMMAND row (option type 1 or 2, which carries its own
    ``options`` list instead of a ``value``) has no name to bind and is skipped
    rather than recorded with an empty value that a handler would then treat as
    "the user passed nothing".
    """
    out: dict[str, str] = {}
    if not isinstance(raw, list):
        return out
    for opt in raw:
        if not isinstance(opt, dict):
            continue
        name = str(opt.get("name", "") or "")
        if not name or "value" not in opt:
            continue
        out[name] = str(opt["value"])
    return out


def _focused_option(raw: Any) -> str:
    """The name of the top-level option an autocomplete request is for, or ""."""
    if not isinstance(raw, list):
        return ""
    for opt in raw:
        if isinstance(opt, dict) and opt.get("focused") is True:
            return str(opt.get("name", "") or "")
    return ""


#: Discord's ceiling on the values one string select can return.
_MAX_SELECT_VALUES = 25


def _select_values(raw: Any) -> list[str]:
    """A string-select press's ``data.values``, or ``[]`` when malformed.

    All or nothing: a list that is too long or holds a non-string is dropped
    whole rather than trimmed, so the picks are never a subset nobody chose.
    """
    if not isinstance(raw, list) or len(raw) > _MAX_SELECT_VALUES:
        return []
    if not all(isinstance(value, str) for value in raw):
        return []
    return list(raw)


def _find_button_label(components: list[dict], custom_id: str) -> str:
    """Recover the pressed button's display text from the message's components
    (custom_id carries only our compact routing data)."""
    for row in components:
        for btn in row.get("components", []):
            if btn.get("custom_id") == custom_id:
                return btn.get("label", "")
    return ""
