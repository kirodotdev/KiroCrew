"""``ctx.slack``: an app's own messages in a configured Slack channel, and its thread links.

An app that mirrors its work into the team's Slack (an incident board: one message per
incident, edited as it changes, a reply in its thread reaching the investigation) needs
the gateway's Slack connection. Before this seam such an app read the client and the
session linker off the dashboard state by private name, which hands it every channel the
bot can reach, every message the bot ever posted and every thread on the session map. The
owner's ruling on that reach (D7, option A, "declare, then grant by scope") is: post and
edit only in a configured channel, link a thread only to the app's own slot, and show the
capability at install. So this seam (App Kit level 50, ``link_thread`` level 58):

* is a declared capability: ``permissions.slack`` as the literal ``true``, a staged grant
  family (``apps/slack_grant.py``): shown at the trust prompt and in the CLI's install
  summary, approved by an install, held back on an update that adds it. ``ctx.slack`` is
  ``None`` without it.
* is checked by the host on every call, never only when the context was built: the live
  manifest must still declare it, the owner's approval must hold it, and the owner's
  enable must stand, read from the sandbox-sealed marker
  (``host_exec_grants.host_exec_granted``), not from ``installed.json``.
* posts only into a configured channel: a key of ``slack.channels`` in the gateway's
  config, a channel the owner set up for Kiro Crew in Settings → Messaging Channels →
  Slack. The config is read-only to every sandbox, so neither the app's agent nor its sandboxed code can add
  one. A config that cannot be read configures none.
* edits, replies under and links only the app's own messages: the gateway records every
  message it posted for the app (``apps/app_slack_posts.py``) before ``post`` returns, and
  a timestamp it did not record is refused, because the one bot posts for every session and
  Slack lets it edit each of those messages.
* links a thread only to a live chat slot the app owns (``slot._app`` is the app's name,
  the ownership rule of the app-owned chat slots), through the dashboard's own
  ``alink_slack``: one transaction that records the link as the app's in the
  sandbox-hidden post store, stages the binding where neither the inbound router nor the
  outbound mirror reads it, writes it, and only then makes it the session's link. It never
  hands over a thread another conversation holds.
* posts text and a fixed block subset only (:data:`DISPLAY_TYPES`), which it rebuilds from
  each block's known keys, so nothing an app adds beside them reaches Slack: no button,
  menu, input or id the gateway would route a click by (it dispatches Slack clicks to its
  own handlers by ``action_id``), no image or other remote media, and no mention element.
  The blocks are one JSON tree for the checks, the redaction and the send alike.
  Free-form Block Kit is kirodotdev/KiroCrew#47525.
* is governed as every other egress leg is: a post, an edit and a thread link ask the
  app's own ``capabilities.messaging`` grant and the ``channels`` scope for Slack first,
  both with the app's identity, so a ceiling or a profile that denies either reaches no
  channel through this seam. A link sends the slot's turns into the thread from then on,
  so a turn mirrored into a thread an app linked asks the same again
  (:func:`linked_thread_refusal`), and a revocation after the link holds. Which app linked
  a thread is read from the hidden store alone (``app_slack_posts.link_owner``), never from
  the session map, so no field in ``session_map.json`` changes whose rules apply.
* redacts everything it posts with the gateway's outbound pass (``ctx.scrub.outbound``),
  the text and every string in the blocks, keys included, on top of whatever the app
  did, and defangs every broadcast and mention through the display sink the gateway's
  other Slack legs use; a host whose redaction cannot compose posts nothing.

Every post, edit and link, allowed or refused, writes one Security Event Log row with the
app as the caller (``app:<name>``) and source ``app_context``, so a refusal is always a
denial row. The two read-only predicates, :meth:`AppSlackSDK.available` and
:meth:`AppSlackSDK.allows_channel`, write none: they only answer. Nothing here names an
app, and nothing holds per-caller state.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Iterable
from typing import Any, NoReturn

logger = logging.getLogger(__name__)

#: A Slack channel id: ``C`` (public), ``G`` (private) or ``D`` (direct), then upper-case
#: letters and digits.
CHANNEL_RE = re.compile(r"[CDG][A-Z0-9]{2,63}\Z")
#: A Slack message timestamp, ``<seconds>.<micros>``.
TS_RE = re.compile(r"[0-9]{1,12}\.[0-9]{1,9}\Z")

#: The manifest key under ``permissions`` that declares this capability.
PERMISSION = "slack"

#: Refused: the live manifest does not declare ``permissions.slack``.
NOT_DECLARED = "not_declared"
#: Refused: an update added the declaration and the owner has not approved it yet.
NOT_APPROVED = "not_approved"
#: Refused: the owner's enable marker is absent, or the grant cannot be read.
NOT_ENABLED = "not_enabled"
#: Refused: an argument that is not the shape the call takes.
INVALID_ARGUMENT = "invalid_argument"
#: Refused: the channel is not a key of the gateway's ``slack.channels``.
CHANNEL_NOT_CONFIGURED = "channel_not_configured"
#: Refused: the timestamp names no message the gateway posted for this app.
NOT_OWN_MESSAGE = "not_own_message"
#: Refused: governance denies the send (the app's ``capabilities.messaging`` grant, or
#: the ``channels`` scope for Slack), as on every other egress leg.
CHANNEL_NOT_PERMITTED = "channel_not_permitted"
#: Raised as :class:`AppSlackUnavailable`: the gateway has no Slack connection.
SLACK_UNAVAILABLE = "slack_unavailable"
#: Refused: no live chat slot this app owns has the key.
NOT_OWN_SLOT = "not_own_slot"
#: Refused: another conversation already holds the thread, or the slot another thread.
THREAD_LINKED = "thread_linked"
#: Refused: the channel is pinned to an agent the slot does not run.
CHANNEL_AGENT_MISMATCH = "channel_agent_mismatch"
#: Refused: the app's links already name ``app_slack_posts.MAX_LINKS`` threads.
LINK_LIMIT = "link_limit"

#: The longest message text a call takes, Slack's own limit for ``text``.
MAX_TEXT_CHARS = 40_000
#: The most blocks one message takes, Slack's own limit.
MAX_BLOCKS = 50
#: The largest serialized ``blocks`` a call takes.
MAX_BLOCKS_BYTES = 64 * 1024
#: The longest slot key :meth:`AppSlackSDK.link_thread` takes.
MAX_SLOT_KEY_CHARS = 256

#: The blocks a message may carry: a fixed subset this seam rebuilds itself (a ``header``
#: with a ``plain_text`` text, a ``section`` with a text and up to :data:`MAX_FIELDS`
#: fields, a ``context`` with up to :data:`MAX_ELEMENTS` text elements, a ``divider``),
#: and the two text objects inside them. Each is rebuilt from its known keys alone and
#: anything else is refused, so a message carries no button, menu, input, image, mention
#: element (``broadcast``, ``usergroup``, ``user``) or id a click could be routed by, and
#: nothing that makes Slack fetch remote media. Free-form Block Kit is not part of this
#: seam (kirodotdev/KiroCrew#47525).
DISPLAY_TYPES = frozenset({"header", "section", "context", "divider", "mrkdwn", "plain_text"})
#: The most fields one ``section`` and the most elements one ``context`` take, Slack's own.
MAX_FIELDS = 10
MAX_ELEMENTS = 10

_OP_POST = "slack_post"
_OP_UPDATE = "slack_update"
_OP_LINK = "slack_link_thread"
#: The operation a turn's mirror into a thread an app linked is vetted and audited as.
_OP_MIRROR = "slack_mirror"


class AppSlackRefused(PermissionError):
    """``ctx.slack`` refused the call before touching Slack; :attr:`code` says why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AppSlackUnrecorded(RuntimeError):
    """A post went out to Slack, but the gateway could not record it as the app's own.

    :attr:`ts` is the posted message's timestamp, so the caller sees that the message
    exists. An edit of it, a reply under it and a thread link to it are refused as
    ``not_own_message``, as for any unrecorded message.
    """

    code = "post_unrecorded"

    def __init__(self, ts: str) -> None:
        super().__init__(f"{self.code}: {ts}")
        self.ts = ts


class AppSlackUnavailable(RuntimeError):
    """The gateway has no Slack connection to post with (:data:`SLACK_UNAVAILABLE`)."""

    code = SLACK_UNAVAILABLE

    def __init__(self) -> None:
        super().__init__(SLACK_UNAVAILABLE)


def _audit(app_name: str, operation: str, outcome: str, *, resources: str, error: str) -> None:
    """One row for one decision, the app as the caller. Best effort, as admission's is."""
    _audit_as(f"app:{app_name}", operation, outcome, resources=resources, error=error)


def _audit_as(caller: str, operation: str, outcome: str, *, resources: str, error: str) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome=outcome,
            source="app_context",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the decision stands whether or not it is logged
        logger.debug("app slack audit failed", exc_info=True)


def grant_refusal(app_name: str) -> str:
    """Why *app_name* may not use the seam now, or ``""``. Blocking; fails closed."""
    from kiro_crew.apps.slack_grant import SLACK

    return SLACK.refusal(app_name)


def _vet_slack_channel(app_name: str) -> str:
    """The ``channels`` scope for Slack, asked as *app_name*; ``""`` when permitted.

    ``channel_delivery._vet_channel_send``'s check (the same scope, member, session key,
    tool name and fail-closed audit), with the app named, so ``resolve_active_scope``
    applies the app's own profile on top of the ceiling. Any evaluation error denies.
    """
    try:
        from kiro_crew.messaging.link import SLACK_NAMESPACE
        from kiro_crew.platform.governance_profiles import HOST_SESSION_KEY, vet_and_audit

        decision = vet_and_audit(
            "channels",
            SLACK_NAMESPACE,
            session_key=HOST_SESSION_KEY,
            tool_name="channel.send_message",
            app=app_name,
            fail_closed=True,
        )
        if not getattr(decision, "permitted", False):
            return f"channel {SLACK_NAMESPACE} is denied by the active governance profile"
    except Exception:  # noqa: BLE001 - an evaluation that errored must deny
        logger.warning("app slack channel governance check failed", exc_info=True)
        return "governance evaluation unavailable"
    return ""


def _governance_refusal(app_name: str, operation: str) -> str:
    """Governance for one send of *app_name*'s through Slack; ``""`` when it may go.

    The order every other egress leg asks in: the app's own ``capabilities.messaging``
    grant (``channel_delivery._vet_app_messaging``), then the ``channels`` scope for Slack
    (:func:`_vet_slack_channel`). Both are fail-closed, audited by ``vet_and_audit`` and
    asked with the app's identity, so a denial in the app's own profile refuses exactly as
    one in the ceiling does.
    """
    from kiro_crew.dashboard.handlers.messaging import _vet_app_messaging
    from kiro_crew.platform.governance_profiles import HOST_SESSION_KEY

    return _vet_app_messaging(app_name, HOST_SESSION_KEY, tool_name=operation) or (
        _vet_slack_channel(app_name)
    )


def linked_thread_refusal(channel: str, thread_ts: str) -> str:
    """Why a turn may not go into Slack thread *thread_ts* of *channel* now; ``""`` if it may.

    For the gateway's own legs that post a turn into a linked thread (the turn's mirror, its
    approval prompts and its notices). ``""`` for a thread no app linked, which is held to
    the person's rules as before. A thread an app linked through
    :meth:`AppSlackSDK.link_thread` (``app_slack_posts.link_owner``, read by the thread alone
    from the sandbox-hidden store, never from the session map) sends only while a post of
    that app's there would pass: a link of the app's current install, the grant, a
    configured *channel* and governance (:func:`_governance_refusal`), asked again for every
    turn, so a revocation after the link holds. A refusal writes one ``slack_mirror`` denial
    row, under the app when it is known. Blocking; any error refuses.
    """
    resources = (
        f"channel={channel if _is_channel(channel) else '?'} "
        f"ts={thread_ts if _is_ts(thread_ts) else '?'}"
    )
    from kiro_crew.apps import app_slack_posts

    try:
        owner = app_slack_posts.link_owner(thread_ts)
    except Exception as exc:  # noqa: BLE001 - a record that cannot be read proves nothing
        refusal = f"link record unreadable: {type(exc).__name__}"
        _audit_as("app_slack", _OP_MIRROR, "denied", resources=resources, error=refusal)
        return refusal
    if owner is None:
        return ""
    app_name, current = owner
    try:
        refusal = "" if current else "a link of an earlier install of the app"
        if not refusal:
            refusal = grant_refusal(app_name)
        if not refusal and channel not in configured_channels():
            refusal = CHANNEL_NOT_CONFIGURED
        if not refusal:
            denied = _governance_refusal(app_name, _OP_MIRROR)
            refusal = f"{CHANNEL_NOT_PERMITTED}: {denied}" if denied else ""
    except Exception as exc:  # noqa: BLE001 - a check that errored must refuse
        refusal = f"check unavailable: {type(exc).__name__}"
    if refusal:
        _audit(app_name, _OP_MIRROR, "denied", resources=resources, error=refusal)
    return refusal


def configured_channels() -> frozenset[str]:
    """The channel ids the gateway's config sets up (keys of ``slack.channels``). Blocking.

    A config that cannot be loaded configures none, so every channel is refused.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        channels = KiroCrewConfig.load().slack_channels
    except Exception:  # noqa: BLE001 - an unreadable config configures no channel
        logger.warning("the Slack channel config could not be read; no channel is configured")
        return frozenset()
    if not isinstance(channels, dict):
        return frozenset()
    return frozenset(key for key in channels if isinstance(key, str))


def _is_channel(value: Any) -> bool:
    return isinstance(value, str) and CHANNEL_RE.fullmatch(value) is not None


def _is_ts(value: Any) -> bool:
    return isinstance(value, str) and TS_RE.fullmatch(value) is not None


def _text_ok(text: Any) -> bool:
    return isinstance(text, str) and bool(text.strip()) and len(text) <= MAX_TEXT_CHARS


def _as_json_tree(blocks: Any) -> Any:
    """*blocks* as the plain JSON tree Slack receives; :data:`_NOT_JSON` when it is not one.

    Validation, redaction and the send all read this one tree, so a tuple or any other
    container that serializes as a list cannot hold a string or an element they do not
    all see. ``None`` stays ``None``; anything that does not round-trip through strict
    JSON (a set, an object, a cycle, a tuple key, ``NaN``) is refused by the caller.
    """
    if blocks is None:
        return None
    try:
        return json.loads(json.dumps(blocks, allow_nan=False))
    except (TypeError, ValueError, RecursionError):
        return _NOT_JSON


#: :func:`_as_json_tree`'s answer for a value that is not a JSON tree; no check passes it.
_NOT_JSON = object()


def _text_object(item: Any, *, plain_only: bool = False) -> dict[str, Any]:
    """*item* rebuilt as a ``mrkdwn`` or ``plain_text`` text object; :class:`ValueError`."""
    kinds = ("plain_text",) if plain_only else ("mrkdwn", "plain_text")
    if not isinstance(item, dict) or item.get("type") not in kinds:
        raise ValueError("not a text object")
    flag = "emoji" if item["type"] == "plain_text" else "verbatim"
    if set(item) - {"type", "text", flag} or not isinstance(item.get("text"), str):
        raise ValueError("not a text object")
    rebuilt: dict[str, Any] = {"type": item["type"], "text": item["text"]}
    if flag in item:
        if not isinstance(item[flag], bool):
            raise ValueError("not a text object")
        rebuilt[flag] = item[flag]
    return rebuilt


def _text_objects(items: Any, limit: int) -> list[dict[str, Any]]:
    if not isinstance(items, list) or not 0 < len(items) <= limit:
        raise ValueError("not a list of text objects")
    return [_text_object(item) for item in items]


def _block(item: Any) -> dict[str, Any]:
    """One block of the fixed subset (:data:`DISPLAY_TYPES`), rebuilt; :class:`ValueError`."""
    kind = item.get("type") if isinstance(item, dict) else None
    keys = set(item) if isinstance(item, dict) else set()
    if kind == "divider" and keys == {"type"}:
        return {"type": "divider"}
    if kind == "header" and keys == {"type", "text"}:
        return {"type": "header", "text": _text_object(item["text"], plain_only=True)}
    if kind == "context" and keys == {"type", "elements"}:
        return {"type": "context", "elements": _text_objects(item["elements"], MAX_ELEMENTS)}
    if kind == "section" and {"type"} < keys <= {"type", "text", "fields"}:
        rebuilt: dict[str, Any] = {"type": "section"}
        if "text" in item:
            rebuilt["text"] = _text_object(item["text"])
        if "fields" in item:
            rebuilt["fields"] = _text_objects(item["fields"], MAX_FIELDS)
        return rebuilt
    raise ValueError("not a block this seam sends")


def _rebuilt_blocks(blocks: Any) -> Any:
    """*blocks* (one JSON tree) rebuilt from the fixed subset; :data:`_NOT_JSON` when not one.

    ``None`` stays ``None``. Only the rebuilt tree is ever checked for size, redacted and
    sent, so nothing an app adds beside the known keys reaches Slack.
    """
    if blocks is None:
        return None
    if not isinstance(blocks, list) or len(blocks) > MAX_BLOCKS:
        return _NOT_JSON
    try:
        rebuilt = [_block(item) for item in blocks]
    except ValueError:
        return _NOT_JSON
    if len(json.dumps(rebuilt).encode("utf-8")) > MAX_BLOCKS_BYTES:
        return _NOT_JSON
    return rebuilt


def _scrub(value: Any) -> Any:
    """*value* with every string through the gateway's outbound redaction and display sink.

    Each string, key or value, goes through ``ScrubSDK.outbound`` (the ``ctx.scrub`` pass)
    and then the display sink every proactive Slack leg uses
    (``messaging.renderer.display_safe_for`` with Slack's capabilities and the composed
    redactor), which defangs a broadcast or a mention (``<!channel>``, ``<!here>``,
    ``@channel``) so an app's text notifies no one. Both run inside the ``channels`` output
    seam (``redaction_seams.output_seam``), opened here in the sink as every channel sink
    opens it: a post reaches channel members, so the owner's redaction setting never
    stands down for it, and a post made inside another seam (the owner's chat turn) is
    still a channel post. Raises what either pass raises (``PlatformCompositionError`` on
    a host whose companion could not compose), so the caller posts nothing.
    """
    from kiro_crew import redaction_seams
    from kiro_crew.apps.scrub_sdk import ScrubSDK
    from kiro_crew.messaging.renderer import display_safe_for
    from kiro_crew.platform.context import redact_via_context
    from kiro_crew.slack.transport import SLACK_CAPABILITIES

    scrub = ScrubSDK()

    def walk(item: Any) -> Any:
        if isinstance(item, str):
            return display_safe_for(
                scrub.outbound(item).text, SLACK_CAPABILITIES, redactor=redact_via_context
            )
        if isinstance(item, list):
            return [walk(entry) for entry in item]
        if isinstance(item, dict):
            return {walk(key): walk(entry) for key, entry in item.items()}
        return item

    with redaction_seams.output_seam(redaction_seams.CHANNELS):
        return walk(value)


class AppSlackSDK:
    """``ctx.slack`` for one app: its own messages in configured channels, and thread links."""

    def __init__(self, app_name: str, http_app: Any = None) -> None:
        self._app_name = app_name
        self._http_app = http_app

    @property
    def app_name(self) -> str:
        return self._app_name

    # ── the gateway's state and client ──

    def _state(self) -> Any:
        getter = getattr(self._http_app, "get", None)
        return getter("state") if callable(getter) else None

    def _client(self) -> Any:
        return getattr(self._state(), "slack_client", None)

    # ── read-only predicates ──

    def available(self) -> bool:
        """Whether a post could go out now: the grant holds and Slack is connected. Blocking.

        Reads the grant (files), so call it through ``asyncio.to_thread`` from the event
        loop. Writes no audit row: it only answers.
        """
        if grant_refusal(self._app_name):
            return False
        return self._client() is not None

    def allows_channel(self, channel: str) -> bool:
        """Whether *channel* is a channel the owner configured for Kiro Crew. Blocking.

        Reads the gateway's config, so call it through ``asyncio.to_thread`` from the event
        loop. ``False`` for a value that is not a Slack channel id. Writes no audit row.
        """
        return _is_channel(channel) and channel in configured_channels()

    # ── the checks every write shares ──

    def _deny(self, operation: str, code: str, resources: str, error: str = "") -> NoReturn:
        _audit(self._app_name, operation, "denied", resources=resources, error=error or code)
        raise AppSlackRefused(code)

    def _gate(
        self, operation: str, channel: str, resources: str, own_ts: Iterable[str] = ()
    ) -> None:
        """Every check a write makes before Slack is touched. Blocking; raises a refusal.

        The grant, a configured *channel*, then governance (:func:`_governance_refusal`),
        for a post, a reply under a thread, an edit and a thread link alike: a link sends
        the slot's turns into the thread from then on, so it is egress too. Then each of
        *own_ts* must be one of the app's own messages.
        """
        refusal = grant_refusal(self._app_name)
        if refusal:
            self._deny(operation, refusal, resources)
        if channel not in configured_channels():
            self._deny(operation, CHANNEL_NOT_CONFIGURED, resources)
        denied = _governance_refusal(self._app_name, operation)
        if denied:
            self._deny(operation, CHANNEL_NOT_PERMITTED, resources, denied)
        from kiro_crew.apps import app_slack_posts

        for ts in own_ts:
            try:
                own = app_slack_posts.is_own(self._app_name, channel, ts)
            except Exception:  # noqa: BLE001 - an unreadable record proves nothing
                self._deny(operation, NOT_OWN_MESSAGE, resources, "post record unreadable")
            if not own:
                self._deny(operation, NOT_OWN_MESSAGE, resources)

    async def _require_client(self, operation: str, resources: str) -> Any:
        client = self._client()
        if client is None:
            await asyncio.to_thread(
                _audit,
                self._app_name,
                operation,
                "failed",
                resources=resources,
                error=SLACK_UNAVAILABLE,
            )
            raise AppSlackUnavailable()
        return client

    async def _scrubbed(self, operation: str, resources: str, value: Any) -> Any:
        try:
            return _scrub(value)
        except Exception as exc:
            await asyncio.to_thread(
                _audit,
                self._app_name,
                operation,
                "failed",
                resources=resources,
                error=f"redaction unavailable: {type(exc).__name__}",
            )
            raise

    # ── writes ──

    async def post(
        self,
        channel: str,
        text: str,
        *,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> str:
        """Post *text* (and *blocks*) in *channel*, and return the new message's timestamp.

        *channel* must be a configured channel; *thread_ts*, when given, must be one of
        this app's own messages there, so a reply lands only under a thread the app
        started. *blocks* are the fixed subset (:data:`DISPLAY_TYPES`), rebuilt from their
        known keys, so the message carries nothing a click runs, no mention element and
        nothing that makes Slack fetch remote media. The text and every string in the
        blocks go through the gateway's outbound redaction and the Slack display sink,
        which defangs a broadcast or a mention, first. The message is recorded as the
        app's own before the call returns, so :meth:`update`, a reply and :meth:`link_thread`
        accept it. Raises :class:`AppSlackRefused` before anything is sent,
        :class:`AppSlackUnavailable` with no Slack connection, what the Slack client
        raised when the API call failed, and :class:`AppSlackUnrecorded` (carrying the
        ``ts``) when the message went out but could not be recorded, after a ``failed``
        row: a timestamp is returned only for a message the app owns on record. ``""``
        when Slack answered with no timestamp, after a ``failed`` row.
        """
        resources = f"channel={channel if _is_channel(channel) else '?'}"
        # One JSON tree, rebuilt from the fixed block subset, for the checks, the
        # redaction and the send alike.
        blocks = _rebuilt_blocks(_as_json_tree(blocks))
        if (
            not _is_channel(channel)
            or not _text_ok(text)
            or blocks is _NOT_JSON
            or (thread_ts is not None and not _is_ts(thread_ts))
        ):
            await asyncio.to_thread(self._deny, _OP_POST, INVALID_ARGUMENT, resources)
        own = (thread_ts,) if thread_ts is not None else ()
        await asyncio.to_thread(self._gate, _OP_POST, channel, resources, own)
        client = await self._require_client(_OP_POST, resources)
        safe_text = await self._scrubbed(_OP_POST, resources, text)
        safe_blocks = await self._scrubbed(_OP_POST, resources, blocks)
        try:
            if safe_blocks:
                ts = await client.post_blocks(channel, safe_blocks, safe_text, thread_ts=thread_ts)
            else:
                ts = await client.post_message(channel, safe_text, thread_ts=thread_ts)
        except Exception as exc:
            await asyncio.to_thread(
                _audit,
                self._app_name,
                _OP_POST,
                "failed",
                resources=resources,
                error=type(exc).__name__,
            )
            raise
        if not _is_ts(ts):
            await asyncio.to_thread(
                _audit, self._app_name, _OP_POST, "failed", resources=resources, error="no ts"
            )
            return ""
        resources = f"{resources} ts={ts}"
        await asyncio.to_thread(self._record_post, channel, ts, resources)
        return str(ts)

    def _record_post(self, channel: str, ts: str, resources: str) -> None:
        from kiro_crew.apps import app_slack_posts

        try:
            app_slack_posts.record(self._app_name, channel, ts)
        except Exception as exc:
            # The message is out but not the app's own on record: say so, never ``allowed``.
            logger.warning("app %s: a posted Slack message could not be recorded", self._app_name)
            _audit(
                self._app_name,
                _OP_POST,
                "failed",
                resources=resources,
                error=f"not recorded: {type(exc).__name__}",
            )
            raise AppSlackUnrecorded(ts) from exc
        _audit(self._app_name, _OP_POST, "allowed", resources=resources, error="")

    async def update(
        self,
        channel: str,
        ts: str,
        *,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
    ) -> None:
        """Edit the app's own message *ts* in *channel* to *text* (and *blocks*).

        The same checks as :meth:`post`, and *ts* must be a message the gateway posted
        for this app. Raises like :meth:`post`.
        """
        resources = (
            f"channel={channel if _is_channel(channel) else '?'} ts={ts if _is_ts(ts) else '?'}"
        )
        # One JSON tree, rebuilt from the fixed block subset, for the checks, the
        # redaction and the send alike.
        blocks = _rebuilt_blocks(_as_json_tree(blocks))
        shape_ok = (
            _is_channel(channel) and _is_ts(ts) and _text_ok(text) and blocks is not _NOT_JSON
        )
        if not shape_ok:
            await asyncio.to_thread(self._deny, _OP_UPDATE, INVALID_ARGUMENT, resources)
        await asyncio.to_thread(self._gate, _OP_UPDATE, channel, resources, (ts,))
        client = await self._require_client(_OP_UPDATE, resources)
        safe_text = await self._scrubbed(_OP_UPDATE, resources, text)
        safe_blocks = await self._scrubbed(_OP_UPDATE, resources, blocks)
        try:
            await client.update_message(channel, ts, text=safe_text, blocks=safe_blocks)
        except Exception as exc:
            await asyncio.to_thread(
                _audit,
                self._app_name,
                _OP_UPDATE,
                "failed",
                resources=resources,
                error=type(exc).__name__,
            )
            raise
        await asyncio.to_thread(
            _audit, self._app_name, _OP_UPDATE, "allowed", resources=resources, error=""
        )

    async def link_thread(self, slot_key: str, channel: str, thread_ts: str) -> None:
        """Route replies in the app's own thread *thread_ts* to its own chat slot *slot_key*.

        ``DashboardState.alink_slack``, after the grant, a configured *channel*,
        governance (the link sends the slot's turns into the thread, so it asks what a post
        asks), a *thread_ts* the gateway posted for this app there, and a live slot under
        *slot_key* that this app owns (``slot._app``); ``alink_slack`` starts on that same
        slot with no await between, and checks it is still the slot under *slot_key* before
        it commits. The link never hands a thread over: a thread another conversation holds
        or stages, or a slot already linked to another thread, is :data:`THREAD_LINKED`, a
        channel pinned to an agent the slot does not run is :data:`CHANNEL_AGENT_MISMATCH`,
        and an app whose links name ``app_slack_posts.MAX_LINKS`` threads is
        :data:`LINK_LIMIT`. The link is recorded as this app's in the sandbox-hidden store
        before the binding is written, and the binding is written before anything routes or
        mirrors by it; a write that fails leaves no binding. Every turn mirrored into the
        thread asks :func:`linked_thread_refusal` again. An identical link that stands is a
        no-op. Raises :class:`AppSlackRefused`, :class:`AppSlackUnavailable` with no
        dashboard state, and what the link raised.
        """
        key_ok = isinstance(slot_key, str) and 0 < len(slot_key) <= MAX_SLOT_KEY_CHARS
        resources = (
            f"slot={slot_key if key_ok else '?'} "
            f"channel={channel if _is_channel(channel) else '?'} "
            f"ts={thread_ts if _is_ts(thread_ts) else '?'}"
        )
        if not key_ok or not _is_channel(channel) or not _is_ts(thread_ts):
            await asyncio.to_thread(self._deny, _OP_LINK, INVALID_ARGUMENT, resources)
        await asyncio.to_thread(self._gate, _OP_LINK, channel, resources, (thread_ts,))
        state = self._state()
        linker = getattr(state, "alink_slack", None)
        getter = getattr(state, "get_slot", None)
        if not callable(linker) or not callable(getter):
            await asyncio.to_thread(
                _audit,
                self._app_name,
                _OP_LINK,
                "failed",
                resources=resources,
                error=SLACK_UNAVAILABLE,
            )
            raise AppSlackUnavailable()
        slot = getter(slot_key)
        if slot is None or getattr(slot, "_app", "") != self._app_name:
            await asyncio.to_thread(self._deny, _OP_LINK, NOT_OWN_SLOT, resources)
        from kiro_crew.apps.app_slack_posts import LinkLimitReached
        from kiro_crew.dashboard.state import SlackChannelAgentMismatch, SlackThreadTaken

        try:
            await linker(slot_key, thread_ts, channel, app=self._app_name)
        except SlackThreadTaken:
            await asyncio.to_thread(self._deny, _OP_LINK, THREAD_LINKED, resources)
        except SlackChannelAgentMismatch:
            await asyncio.to_thread(self._deny, _OP_LINK, CHANNEL_AGENT_MISMATCH, resources)
        except LinkLimitReached:
            await asyncio.to_thread(self._deny, _OP_LINK, LINK_LIMIT, resources)
        except Exception as exc:
            await asyncio.to_thread(
                _audit,
                self._app_name,
                _OP_LINK,
                "failed",
                resources=resources,
                error=type(exc).__name__,
            )
            raise
        await asyncio.to_thread(
            _audit, self._app_name, _OP_LINK, "allowed", resources=resources, error=""
        )


__all__ = [
    "AppSlackUnrecorded",
    "CHANNEL_AGENT_MISMATCH",
    "CHANNEL_NOT_PERMITTED",
    "CHANNEL_NOT_CONFIGURED",
    "CHANNEL_RE",
    "DISPLAY_TYPES",
    "INVALID_ARGUMENT",
    "LINK_LIMIT",
    "MAX_BLOCKS",
    "MAX_BLOCKS_BYTES",
    "MAX_ELEMENTS",
    "MAX_FIELDS",
    "MAX_SLOT_KEY_CHARS",
    "MAX_TEXT_CHARS",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "NOT_OWN_MESSAGE",
    "NOT_OWN_SLOT",
    "PERMISSION",
    "SLACK_UNAVAILABLE",
    "THREAD_LINKED",
    "TS_RE",
    "AppSlackRefused",
    "AppSlackSDK",
    "AppSlackUnavailable",
    "configured_channels",
    "grant_refusal",
    "linked_thread_refusal",
]
