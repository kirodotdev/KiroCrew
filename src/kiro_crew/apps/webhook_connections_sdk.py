"""``ctx.webhook_connections``: an app connects an outside program to its own Bots and chats.

A webhook connection is one token bound to one place (``kiro_crew.webhook_connections``):
the program that holds it sends text to ``POST /api/hooks/send`` and the text arrives
there. The owner makes connections in Settings > Webhooks and a session makes them to
itself; this seam (App Kit level 112) lets an app make them, and only this far:

* it is a declared capability: ``permissions.webhookConnections`` as the literal ``true``,
  a staged grant family (``apps/webhook_connections_grant.py``) shown at the trust prompt
  and held back on an update that adds it. ``ctx.webhook_connections`` is ``None`` without
  it, and every call reads the declaration, the owner's approval and the owner's sealed
  enable again (``flag_grant.FlagGrant.refusal``).
* a connection goes only to a chat slot of the app's own (``ctx.chat_slots``: its name on
  the slot, under its key prefix) or to a Bot of its own (``ctx.members``: its name as the
  Bot's ``source``). A person's chat, another app's, and a Bot a person made are refused
  as :data:`NOT_OWNED`, like an id that names nothing, so the answer tells an app nothing
  about what it does not own.
* a connection is stamped ``created_by`` ``app:<name>``; :meth:`~AppWebhookConnectionsSDK.list`
  shows only those, and ``rotate`` and ``remove`` answer any other id :data:`UNKNOWN_CONNECTION`.
* the limit is a session's (``webhook_connections.MAX_PER_SESSION``), and an expiry, when
  the app sets one, is at most ``SESSION_TTL_MAX_SECONDS``. With none the connection lasts
  until the app or the owner removes it, or the app is uninstalled (:func:`forget_app`).

The token is returned once, by ``create`` and ``rotate``, and never read again. Every call
writes one Security Event Log row as ``app:<name>``, source ``app_context``, naming the
connection id and never the token. It is gateway-only: it adds no route, no MCP tool and no
backend SDK name, and nothing here names an app.
"""

from __future__ import annotations

import asyncio
import builtins
import logging
import time
from collections.abc import Callable
from typing import Any

from kiro_crew.apps import flag_grant

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions`` that declares this capability.
PERMISSION = "webhookConnections"

#: Refused: the live manifest does not declare ``permissions.webhookConnections``.
NOT_DECLARED = flag_grant.NOT_DECLARED
#: Refused: the owner has not approved it (an update that added it waits).
NOT_APPROVED = flag_grant.NOT_APPROVED
#: Refused: the owner's enable marker is absent or unreadable.
NOT_ENABLED = flag_grant.NOT_ENABLED
#: Refused: an argument that is not one; the message says which.
INVALID_ARGUMENT = "invalid_argument"
#: Refused: the chat or Bot is not this app's own, or does not exist.
NOT_OWNED = "not_owned"
#: Refused: the app's own chat or Bot cannot take messages now (a closed chat).
TARGET_UNAVAILABLE = "target_unavailable"
#: Refused: no connection of this app has that id.
UNKNOWN_CONNECTION = "unknown_connection"
#: Refused: that connection has passed its end, so a new token would not work.
EXPIRED = "expired"
#: Refused: the app already holds as many connections as it may, or the gateway does.
LIMIT_REACHED = "limit_reached"
#: Refused: the security policy turned inbound webhooks off.
LOCKED_BY_POLICY = "locked_by_policy"
#: Refused: the connection store or the Bot roster cannot be read, or there is no dashboard.
UNAVAILABLE = "unavailable"

OP_CREATE = "webhook_connection_create"
OP_LIST = "webhook_connections"
OP_ROTATE = "webhook_connection_rotate"
OP_REMOVE = "webhook_connection_remove"

_ROW_KEYS = (
    "id",
    "label",
    "target",
    "instruction",
    "enabled",
    "require_signature",
    "created_at",
    "expires_at",
    "last_used_at",
    "rotated_at",
    "previous_until",
)


class AppWebhookConnectionRefused(PermissionError):
    """``ctx.webhook_connections`` refused the call and changed nothing; :attr:`code` says why."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def creator_of(app_name: str) -> str:
    """The ``created_by`` stamp of *app_name*'s connections."""
    from kiro_crew.webhook_connections import APP_CREATOR_PREFIX

    return f"{APP_CREATOR_PREFIX}{app_name}"


def grant_refusal(app_name: str) -> str:
    """Why *app_name* may not use the seam now, or ``""``. Blocking; fails closed."""
    from kiro_crew.apps.webhook_connections_grant import WEBHOOK_CONNECTIONS

    return WEBHOOK_CONNECTIONS.refusal(app_name)


def bot_refusal(app_name: str, bot_id: str) -> str:
    """Why the Bot *bot_id* is not *app_name*'s own now, or ``""``. Blocking; fails closed.

    The reading ``ctx.members`` does. A Bot's id can pass to a person's Bot, so a
    connection's every message asks again.
    """
    from kiro_crew.apps import app_members_sdk as members

    try:
        _cfg, name, _record = members._owned_record(app_name, members._check_member_id(bot_id))
    except members.AppMemberRefused as exc:
        return UNAVAILABLE if exc.code == members.ROSTER_UNREADABLE else NOT_OWNED
    return "" if name else NOT_OWNED


def forget_app(app_name: str) -> int:
    """Remove every connection *app_name* made; how many. Blocking: its uninstall calls it.

    Raises ``webhooks.WebhookStoreUnreadable`` when the store cannot be read, in which case
    no webhook is admitted at all.
    """
    from kiro_crew import webhooks

    return webhooks.token_store().delete_by_creator(creator_of(app_name))


def _audit(app_name: str, operation: str, outcome: str, resources: str, error: str) -> None:
    """One row for one call, the app as the caller. Best effort, as admission's is."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=creator_of(app_name),
            operation=operation,
            outcome=outcome,
            source="app_context",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the decision stands whether or not it is logged
        logger.debug("app webhook connection audit failed", exc_info=True)


def _row(entry: dict[str, Any]) -> dict[str, Any]:
    """A connection as its app reads it: never a token or a hash."""
    return {key: entry.get(key) for key in _ROW_KEYS}


def _expires_at(hours: Any) -> float | None:
    from kiro_crew.webhook_connections import SESSION_TTL_MAX_SECONDS

    if hours is None:
        return None
    longest = SESSION_TTL_MAX_SECONDS // 3600
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= longest:
        raise AppWebhookConnectionRefused(
            INVALID_ARGUMENT, f"expires_in_hours must be from 1 to {longest}, or None"
        )
    return time.time() + hours * 3600


def _target(chat: Any, bot: Any) -> dict[str, str]:
    from kiro_crew.webhook_connections import TARGET_BOT, TARGET_CHAT, parse_target

    if (chat is None) == (bot is None):
        raise AppWebhookConnectionRefused(INVALID_ARGUMENT, "name one chat or one bot")
    if bot is None:
        return parse_target({"kind": TARGET_CHAT, "id": chat})
    return parse_target({"kind": TARGET_BOT, "id": bot})


class AppWebhookConnectionsSDK:
    """``ctx.webhook_connections``: one app's connections to its own Bots and chats."""

    Refused = AppWebhookConnectionRefused

    def __init__(self, app_name: str, *, http_app: Any = None) -> None:
        """*http_app* is the gateway's Application, read for the dashboard state when called."""
        self._app_name = app_name
        self._http_app = http_app

    @property
    def app_name(self) -> str:
        return self._app_name

    async def create(
        self,
        label: str,
        *,
        chat: str | None = None,
        bot: str | None = None,
        instruction: str = "",
        expires_in_hours: int | None = None,
        require_signature: bool = False,
    ) -> dict[str, Any]:
        """Connect a program to one of the app's own places; the answer holds its token.

        Name exactly one of *chat* (a ``ctx.chat_slots`` key) and *bot* (a ``ctx.members``
        id). *instruction* goes with every message. Returns ``{"url", "token",
        "connection"}``, with ``"signing_secret"`` when *require_signature* is true. The
        token is not shown again. Raises :class:`AppWebhookConnectionRefused`.
        """

        async def work() -> tuple[dict[str, Any], str]:
            from kiro_crew import webhooks
            from kiro_crew.webhook_connections import MAX_PER_SESSION, clean_instruction
            from kiro_crew.webhook_sources import SOURCE_AGENT, source_refusal

            if not isinstance(require_signature, bool):
                raise AppWebhookConnectionRefused(
                    INVALID_ARGUMENT, "require_signature must be a boolean"
                )
            expires_at = _expires_at(expires_in_hours)
            try:
                target = _target(chat, bot)
                kept_instruction = clean_instruction(instruction)
                kept_label = webhooks.sanitize_label(label)
            except webhooks.WebhookError as exc:
                raise AppWebhookConnectionRefused(INVALID_ARGUMENT, str(exc)) from None
            if await asyncio.to_thread(source_refusal, SOURCE_AGENT):
                raise AppWebhookConnectionRefused(LOCKED_BY_POLICY)
            named = await self._own_target_label(target)

            def _mint() -> tuple[str, str, dict[str, Any]]:
                store = webhooks.token_store()
                minted = store.create(
                    kept_label,
                    require_signature=require_signature,
                    target={**target, "label": named},
                    instruction=kept_instruction,
                    created_by=creator_of(self._app_name),
                    expires_at=expires_at,
                    max_for_creator=MAX_PER_SESSION,
                )
                # An uninstall may have removed this app's connections before this one was
                # written, so the grant is read again once it exists.
                refusal = grant_refusal(self._app_name)
                if refusal:
                    store.delete(minted[2]["id"])
                    raise AppWebhookConnectionRefused(refusal)
                return minted

            try:
                minted = await asyncio.to_thread(_mint)
            except webhooks.WebhookStoreUnreadable:
                raise
            except webhooks.WebhookError as exc:
                raise AppWebhookConnectionRefused(LIMIT_REACHED, str(exc)) from None
            return self._minted(minted), f"token:{minted[2]['id']}:{target['kind']}:{target['id']}"

        answer: dict[str, Any] = await self._call(OP_CREATE, work)
        return answer

    async def list(self) -> builtins.list[dict[str, Any]]:
        """The app's own connections, oldest first. Never a token."""

        async def work() -> tuple[list[dict[str, Any]], str]:
            from kiro_crew import webhooks

            entries = await asyncio.to_thread(lambda: webhooks.token_store().public_entries())
            mine = creator_of(self._app_name)
            rows = [_row(entry) for entry in entries if entry["created_by"] == mine]
            return rows, f"connections={len(rows)}"

        answer: list[dict[str, Any]] = await self._call(OP_LIST, work)
        return answer

    async def rotate(self, connection_id: str, *, overlap_seconds: int = 0) -> dict[str, Any]:
        """A new token for one of the app's connections, in ``create``'s shape.

        The old one stops at once and what it still has queued is dropped, or it keeps
        working for *overlap_seconds* (0 to 3600). A connection past its expiry is refused as :data:`EXPIRED`.
        """

        async def work() -> tuple[dict[str, Any], str]:
            from kiro_crew import webhooks
            from kiro_crew.dashboard.webhook_queue import drop_connections

            longest = webhooks.ROTATE_OVERLAP_MAX_SECONDS
            if (
                isinstance(overlap_seconds, bool)
                or not isinstance(overlap_seconds, int)
                or not 0 <= overlap_seconds <= longest
            ):
                raise AppWebhookConnectionRefused(
                    INVALID_ARGUMENT, f"overlap_seconds must be from 0 to {longest}"
                )

            def _rotate() -> tuple[str, str, dict[str, Any]]:
                store = webhooks.token_store()
                self._require_own(store, connection_id)
                try:
                    rotated = store.rotate(connection_id, overlap_seconds=overlap_seconds)
                except webhooks.WebhookTokenExpired:
                    raise AppWebhookConnectionRefused(
                        EXPIRED, "remove it and create another"
                    ) from None
                if rotated is None:
                    raise AppWebhookConnectionRefused(UNKNOWN_CONNECTION)
                return rotated

            minted = await asyncio.to_thread(_rotate)
            if not overlap_seconds:
                drop_connections(self._state(), {connection_id})
            return self._minted(minted), f"token:{connection_id}:overlap={overlap_seconds}"

        answer: dict[str, Any] = await self._call(OP_ROTATE, work)
        return answer

    async def remove(self, connection_id: str) -> None:
        """End one of the app's connections: its token, and its messages still queued."""

        async def work() -> tuple[None, str]:
            from kiro_crew import webhooks
            from kiro_crew.dashboard.webhook_queue import drop_connections

            def _remove() -> None:
                store = webhooks.token_store()
                self._require_own(store, connection_id)
                store.delete(connection_id)

            await asyncio.to_thread(_remove)
            drop_connections(self._state(), {connection_id})
            return None, f"token:{connection_id}"

        await self._call(OP_REMOVE, work)

    # ── what every call shares ──

    async def _call(self, operation: str, work: Callable[[], Any]) -> Any:
        """The grant, then *work*; exactly one audit row, whatever the outcome."""
        from kiro_crew.webhooks import WebhookStoreUnreadable

        refused: AppWebhookConnectionRefused
        try:
            refusal = await asyncio.to_thread(grant_refusal, self._app_name)
            if refusal:
                raise AppWebhookConnectionRefused(refusal)
            answer, resources = await work()
        except AppWebhookConnectionRefused as exc:
            refused = exc
        except WebhookStoreUnreadable:
            refused = AppWebhookConnectionRefused(UNAVAILABLE)
        else:
            await asyncio.to_thread(_audit, self._app_name, operation, "success", resources, "")
            return answer
        await asyncio.to_thread(_audit, self._app_name, operation, "denied", "", refused.code)
        raise refused

    def _require_own(self, store: Any, connection_id: Any) -> None:
        entry = store.entry_for(connection_id) if isinstance(connection_id, str) else None
        if entry is None or entry.get("created_by") != creator_of(self._app_name):
            raise AppWebhookConnectionRefused(UNKNOWN_CONNECTION)

    @staticmethod
    def _minted(minted: tuple[str, str, dict[str, Any]]) -> dict[str, Any]:
        from kiro_crew.apps.gateway_origin import loopback_gateway_origin
        from kiro_crew.dashboard.token_auth_paths import SEND_HOOK_PATH

        raw, signing_secret, entry = minted
        origin = loopback_gateway_origin()
        answer: dict[str, Any] = {
            # "" where the gateway has no loopback address: the program's owner knows it.
            "url": f"{origin}{SEND_HOOK_PATH}" if origin else "",
            "token": raw,
            "connection": _row(entry),
        }
        if signing_secret:
            answer["signing_secret"] = signing_secret
        return answer

    def _state(self) -> Any:
        """The dashboard state, or None while there is no gateway."""
        getter = getattr(self._http_app, "get", None)
        return getter("state") if callable(getter) else None

    async def _own_target_label(self, target: dict[str, str]) -> str:
        """The name of *target*, once it is proven this app's own and able to take messages."""
        from kiro_crew.dashboard import webhook_delivery
        from kiro_crew.webhook_connections import TARGET_CHAT

        state = self._state()
        if state is None:
            raise AppWebhookConnectionRefused(UNAVAILABLE)
        is_chat = target["kind"] == TARGET_CHAT
        # Before the target is described: describing a chat loads it from its transcript.
        if is_chat:
            await self._require_own_chat(state, target["id"])
        else:
            await asyncio.to_thread(self._require_own_bot, target["id"])
        named = await webhook_delivery.describe_target(state, target)
        if named.refused:
            raise AppWebhookConnectionRefused(
                TARGET_UNAVAILABLE, webhook_delivery.REASONS[named.refused]
            )
        if is_chat:
            await self._require_own_chat(state, target["id"])
        return named.label

    async def _require_own_chat(self, state: Any, key: str) -> None:
        from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

        slots = ChatSlotSDK(self._app_name, http_app=self._http_app)
        owned = slots.is_own_key(key)
        if owned:
            slot = state.get_slot(key)
            if slot is not None:
                owned = slots.owns(slot)
            else:
                saved_owner = await asyncio.to_thread(slots._saved_owner, state, key)
                owned = saved_owner == self._app_name
        if not owned:
            raise AppWebhookConnectionRefused(NOT_OWNED)

    def _require_own_bot(self, bot_id: str) -> None:
        if code := bot_refusal(self._app_name, bot_id):
            raise AppWebhookConnectionRefused(code)


__all__ = [
    "EXPIRED",
    "INVALID_ARGUMENT",
    "LIMIT_REACHED",
    "LOCKED_BY_POLICY",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "NOT_OWNED",
    "PERMISSION",
    "TARGET_UNAVAILABLE",
    "UNAVAILABLE",
    "UNKNOWN_CONNECTION",
    "AppWebhookConnectionRefused",
    "AppWebhookConnectionsSDK",
    "creator_of",
    "forget_app",
    "grant_refusal",
]
