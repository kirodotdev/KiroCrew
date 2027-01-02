"""The notification feed (list, delete, clear, ack, unack, ack-all), the
per-channel notification settings, the gateway's Do Not Disturb, and answers on
Bots' notes with the rules they make.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.messaging import (
        DashboardState,
        KiroCrewConfig,
        _sel,
        body_not_object_error,
        clear_cron_item_recorded,
        cron_item_pending,
        cron_note_transition,
        live,
        logger,
        mark_cron_item_recorded,
        recorded_cron_item,
        take_back_cron_item,
        unread_count,
        unsaved,
    )


async def _feed_write_refusal(request: web.Request, operation: str) -> web.Response | None:
    """The owner gate for a feed write: the owner or a teammate, never another session.

    The feed is the owner's record of cron runs and approvals, so a session that is
    neither may not delete, clear or mark it. Reading it is unchanged.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    return await require_owner_for_dashboard_caller(request, operation)


async def api_notifications(request: web.Request) -> web.Response:
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
    from kiro_crew.notifications import inbox

    state: DashboardState = request.app["state"]
    hidden = _withheld_from(request)
    notes = list(state._notification_log)
    if hidden is not None:
        # Owner-only notes are withheld from anyone but the machine owner, as the
        # live WebSocket and SSE feeds withhold them. Unread is counted over the
        # notes this view returns.
        notes = [note for note in notes if not hidden(note)]
        if len(notes) != len(state._notification_log):
            _audit_withheld("notification")
    # A note held while Smart notification was on keeps its own priority once it is off.
    on = inbox.enabled()
    notes = inbox.as_served(notes, on=on)
    body: dict = {"notifications": notes, "unread": unread_count(notes, on=on)}
    if on and is_owner_dashboard_request(request):
        # Their ids name chats, so only a caller who may read the chat list gets them.
        body["inbox_dismissed"] = await asyncio.to_thread(state.inbox_dismissed.ids)
    return web.json_response(body)


async def api_notification_inbox_dismiss(request: web.Request) -> web.Response:
    """POST /api/notifications/inbox/dismiss — take waits off the Smart notification inbox.

    Body ``{"ids": [id, ...]}``, ids of ``GET /api/notifications/inbox``. It answers and
    rejects nothing: each wait goes on in its chat and is only listed no more. The answer
    names the ids taken (``dismissed``) and counts the others (``refused``): the record is full
    of waits that still go on, or a conductor's item counts other requests by now.
    """
    from kiro_crew.dashboard import tab_waits
    from kiro_crew.dashboard.handlers.notification_inbox import live_wait_ids, with_replies
    from kiro_crew.notifications.inbox_dismissed import MAX_IDS, valid_ids

    denied = await _feed_write_refusal(request, "notifications.inbox_dismiss")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    ids = valid_ids(body.get("ids")) if isinstance(body, dict) else None
    if ids is None:
        return web.json_response(
            {"error": f"ids: 1 to {MAX_IDS} item ids", "code": "invalid_ids"}, status=400
        )
    submitted = set(ids)
    named = {i for i in ids if i.startswith("crew-approval:")}
    ids, crews = await with_replies(state, request, ids)
    try:
        live: set[str] = set()
        if await asyncio.to_thread(state.inbox_dismissed.needs_room, ids):
            # A chat that is still coming back after a restart may wait too, and only a wait
            # that has ended is forgotten.
            loading = await tab_waits.hold_for_every_chat(state)
            if loading is not None:
                return loading
            live = await live_wait_ids(state, request)
        kept = await asyncio.to_thread(state.inbox_dismissed.add, ids, live)
    except OSError:
        return _persist_failed()
    if kept:
        state.broadcast_ws_owners("notification_inbox_dismissed", {"ids": kept})
    taken = [name for name, requests in crews.items() if set(requests) <= set(kept)]
    expanded = {i for requests in crews.values() for i in requests} - submitted
    refused = len(set(ids) - set(kept) - expanded) + len(named - set(taken))
    return web.json_response({"ok": True, "dismissed": [*kept, *taken], "refused": refused})


async def api_notification_delete(request: web.Request) -> web.Response:
    """DELETE /api/notifications — delete a single notification by timestamp."""
    denied = await _feed_write_refusal(request, "notifications.delete")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    ts = body.get("ts", "")
    if not ts:
        return web.json_response({"error": "ts is required"}, status=400)
    refused = _refuse_owner_only_note(request, state, ts, "notifications.delete")
    if refused is not None:
        return refused
    ok = await state.delete_notification(ts)
    if unsaved(state, ts, ok):
        return _persist_failed()
    return web.json_response({"ok": ok})


def _withheld_from(request: web.Request) -> Callable[[dict], bool] | None:
    """Which notes this caller is withheld, or ``None`` for the machine owner.

    Everyone else, a Shared Crew teammate who passes the owner gate included, is
    withheld owner-only notes, which name the machine owner's own accounts.
    """
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.dashboard.ws_event_scope import owner_only_note

    if is_host_owner_dashboard_request(request):
        return None
    return owner_only_note


#: The most notes a Clear all or Mark all read may name: twice the store's ring of 200.
LISTED_MAX = 400


async def _listed_notes(request: web.Request) -> frozenset[str] | web.Response | None:
    """The stored notes a Clear all or Mark all read names (``{"listed": [ts, ...]}``),
    ``None`` for the whole-feed request, which sends no body, or a 400 answer for any
    other body: a body that names no readable list never widens to the whole feed. An entry
    that is not text names no note: a damaged row the list shows has no stamp to send, and
    it must not hold back the notes named with it. With Smart notification off a body that
    names no list is ignored, as before the setting."""
    from kiro_crew.notifications import inbox

    if not getattr(request, "can_read_body", False):
        return None
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 -- not JSON
        body = None
    named = isinstance(body, dict) and isinstance(body.get("listed"), list)
    if not named and not inbox.enabled():
        return None
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "the body must be a JSON object", "code": "invalid_json"}, status=400
        )
    listed = body.get("listed")
    if isinstance(listed, list) and len(listed) <= LISTED_MAX:
        return frozenset(ts for ts in listed if isinstance(ts, str))
    return web.json_response(
        {"error": f"listed: at most {LISTED_MAX} note ts", "code": "invalid_listed"}, status=400
    )


def _not_listed(
    listed: frozenset[str], withheld: Callable[[dict], bool] | None
) -> Callable[[dict], bool]:
    """The notes a listed action leaves alone: every note but those *listed* that the
    caller may see (not *withheld*) and that wait on the person (``inbox.is_waiting``),
    the only notes a Smart notification list shows, whatever the setting is now."""
    from kiro_crew.notifications import inbox

    return lambda note: (
        note.get("ts") not in listed
        or not inbox.is_waiting(note)
        or (withheld is not None and withheld(note))
    )


def _audit_withheld(event_type: str) -> None:
    from kiro_crew.dashboard.ws_event_scope import audit_owner_only_withheld

    audit_owner_only_withheld(event_type)


def _persist_failed() -> web.Response:
    """The answer when a change to the stored notes could not be written."""
    return web.json_response(
        {"error": "Couldn't save the notification change.", "code": "persist_failed"},
        status=500,
    )


def _rules_unreadable() -> web.Response:
    """409 ``store_unreadable``: the rule file cannot be read, so it was not changed."""
    return web.json_response(
        {
            "error": "The learned rules file cannot be read, so it was not changed.",
            "code": "store_unreadable",
        },
        status=409,
    )


def _refuse_owner_only_note(
    request: web.Request, state: DashboardState, ts: str, operation: str
) -> web.Response | None:
    """The refusal for one notification withheld from this caller, else ``None``.

    The list never shows the caller a note withheld from them, so one they name by
    its timestamp is refused rather than changed on the owner's behalf.
    """
    hidden = _withheld_from(request)
    if hidden is None:
        return None
    if not any(note.get("ts") == ts and hidden(note) for note in state._notification_log):
        return None
    _audit_withheld(operation)
    return web.json_response(
        {"error": "Only the owner can change this notification.", "code": "owner_only"},
        status=403,
    )


async def api_notifications_clear(request: web.Request) -> web.Response:
    """POST /api/notifications/clear — clear all notifications."""
    denied = await _feed_write_refusal(request, "notifications.clear")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    withheld = _withheld_from(request)
    listed = await _listed_notes(request)
    if isinstance(listed, web.Response):
        return listed
    if listed is not None:
        # Only the named notes the caller may see; the answer names those cleared.
        persisted, cleared = await state.clear_visible_notifications(_not_listed(listed, withheld))
        if not persisted:
            return _persist_failed()
        if withheld is not None and any(withheld(note) for note in state._notification_log):
            _audit_withheld("notifications_clear")
        return web.json_response({"ok": True, "cleared": [ts for ts in cleared if ts]})
    if withheld is not None and any(withheld(note) for note in state._notification_log):
        # Clear what the caller sees and keep what they are withheld: no whole-feed
        # clear, and no clear broadcast that would empty the owner's. Each cleared
        # note is withdrawn by name once the file holds the result.
        persisted, _cleared = await state.clear_visible_notifications(withheld)
        if not persisted:
            return _persist_failed()
        _audit_withheld("notifications_clear")
        return web.json_response({"ok": True})
    await state.clear_notifications()
    return web.json_response({"ok": True})


async def api_notification_ack(request: web.Request) -> web.Response:
    """POST /api/notifications/ack — mark a single notification as read."""
    denied = await _feed_write_refusal(request, "notifications.ack")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    ts = body.get("ts", "")
    if not ts:
        return web.json_response({"error": "ts is required"}, status=400)
    refused = _refuse_owner_only_note(request, state, ts, "notifications.ack")
    if refused is not None:
        return refused
    ok = await state.ack_notification(ts)
    if unsaved(state, ts, ok):
        return _persist_failed()
    return web.json_response({"ok": ok})


async def api_notification_unack(request: web.Request) -> web.Response:
    """POST /api/notifications/unack — mark a single notification as unread."""
    denied = await _feed_write_refusal(request, "notifications.unack")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    ts = body.get("ts", "")
    if not ts:
        return web.json_response({"error": "ts is required"}, status=400)
    refused = _refuse_owner_only_note(request, state, ts, "notifications.unack")
    if refused is not None:
        return refused
    # Take back the exact entry this note's cron ack added, and nothing for a
    # note read any other way (see dashboard.cron_note_ack). One step per
    # note, so it cannot interleave with that note's ack.
    async with cron_note_transition(state, ts):
        recorded = recorded_cron_item(state, ts)
        step = cron_item_pending(state, ts)
        # The note's own write first: a note that could not be saved stays read, and the job
        # still skips what it reported. The record stays, on disk too and marked pending,
        # until the job gave the entry up, so an unack cut short at any step leaves the next
        # ack or unack what it needs.
        if recorded is not None:
            mark_cron_item_recorded(state, ts, *recorded, pending="unack")
        ok = await state.unack_notification(ts)
        if unsaved(state, ts, ok):
            if recorded is not None:
                mark_cron_item_recorded(state, ts, *recorded, pending=step)
            return _persist_failed()
        if recorded is not None and await take_back_cron_item(state, *recorded):
            clear_cron_item_recorded(state, ts)
            await state._rewrite_notifications_async()
    return web.json_response({"ok": ok})


async def api_notifications_ack_all(request: web.Request) -> web.Response:
    """POST /api/notifications/ack-all — mark all notifications as read."""
    denied = await _feed_write_refusal(request, "notifications.ack_all")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    hidden = _withheld_from(request)
    listed = await _listed_notes(request)
    if isinstance(listed, web.Response):
        return listed
    if listed is not None:
        # Only the named notes the caller may see, through the one writer that saves first,
        # after a change still being saved and before a later one (``acknowledge_visible``).
        leave = _not_listed(listed, hidden)
        withheld = hidden is not None and any(hidden(note) for note in state._notification_log)
        acked = await state.acknowledge_visible_notifications(leave)
        if acked is None:
            return _persist_failed()
        # The named notes the gateway holds unread for this caller: a held one, or one
        # the write could not reach. The caller puts exactly those back.
        unread = [
            n["ts"]
            for n in state._notification_log
            if n.get("ts") in listed
            and not n.get("acked")
            and not (hidden is not None and hidden(n))
        ]
        if withheld:
            _audit_withheld("notification_ack")
        return web.json_response({"ok": True, "acked": acked, "unread": unread})
    # Acknowledge what the caller sees: a note withheld from them keeps its read
    # state, so the ack goes out per entry rather than as "*", once written.
    withheld = hidden is not None and any(hidden(note) for note in state._notification_log)
    if await state.acknowledge_visible_notifications(hidden) is None:
        return _persist_failed()
    if withheld:
        _audit_withheld("notification_ack")
    return web.json_response({"ok": True})


async def api_notification_channels(request: web.Request) -> web.Response:
    """GET /api/notifications/channels — registered channels + user settings.

    Returns every channel the bus knows about, grouped by source (``system``
    or the owning app name), each with its default priority, the user's
    stored settings, and whether it is protected (approval cannot be muted).
    Channels with stored settings but no live registration (e.g. app
    currently disabled) are included so mutes remain visible and editable.
    ``bridge_transports`` lists the transports the notification bridge has a
    sink for, which is what the Settings route control may offer.
    """
    from kiro_crew.notifications.settings import PROTECTED_CHANNELS

    state: DashboardState = request.app["state"]
    registered = state.notification_bus.channels()
    stored = state.notification_channel_settings.all_settings()
    channels = []
    for channel in sorted(set(registered) | set(stored)):
        source = channel.split(".", 1)[0]
        channels.append(
            {
                "channel": channel,
                "source": source,
                "registered": channel in registered,
                "default_priority": registered.get(channel),
                "protected": channel in PROTECTED_CHANNELS,
                "settings": stored.get(channel, {}),
            }
        )
    # The transports a bridge route can actually deliver to (those with a
    # registered sink), so Settings offers no destination that would be skipped.
    bridge = getattr(state, "notification_bridge", None)
    bridge_transports = list(getattr(bridge, "transports", ()) or ())
    return web.json_response({"channels": channels, "bridge_transports": bridge_transports})


async def api_notification_channel_settings(request: web.Request) -> web.Response:
    """PUT /api/notifications/channels/settings — update one channel's settings.

    Body: ``{"channel": str, "muted"?: bool, "priority"?: str|null,
    "deliver_to"?: list[str]|null, "deliver_min_priority"?: str}`` —
    ``priority: null`` clears the override; ``deliver_to: null`` or ``[]`` clears
    the bridge route. Protected channels reject mute and priority-lowering, and
    an unknown transport or floor is refused, with 400.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller
    from kiro_crew.notifications.settings import ChannelSettingsError

    denied = await require_owner_for_dashboard_caller(request, "notifications.channel_settings")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON body", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        # Valid-but-non-object JSON ([], null, "str") would AttributeError on
        # body.get below -- an unintended 500 instead of a validation 400.
        return web.json_response(
            {"error": "body must be a JSON object", "code": "body_not_object"}, status=400
        )
    channel = body.get("channel")
    if not isinstance(channel, str) or not channel.strip():
        return web.json_response({"error": "channel is required"}, status=400)
    channel = channel.strip()
    if len(channel) > 256:
        return web.json_response({"error": "channel name too long"}, status=400)
    muted = body.get("muted")
    if muted is not None and not isinstance(muted, bool):
        return web.json_response({"error": "muted must be a boolean"}, status=400)
    has_priority = "priority" in body
    priority = body.get("priority")
    if has_priority and priority is not None and not isinstance(priority, str):
        return web.json_response({"error": "priority must be a string or null"}, status=400)
    # The bridge route: deliver_to null clears it like [] does; the values are
    # validated in update(), which refuses unknown transports and floors.
    deliver_to = body.get("deliver_to")
    if "deliver_to" in body and deliver_to is None:
        deliver_to = []
    if deliver_to is not None and not isinstance(deliver_to, list):
        return web.json_response(
            {"error": "deliver_to must be a list or null", "code": "invalid_deliver_to"}, status=400
        )
    deliver_min_priority = body.get("deliver_min_priority")
    if deliver_min_priority is not None and not isinstance(deliver_min_priority, str):
        return web.json_response(
            {
                "error": "deliver_min_priority must be a string",
                "code": "invalid_deliver_min_priority",
            },
            status=400,
        )
    try:
        # update() persists via atomic_write (blocking file I/O) -- keep it
        # off the event loop. ChannelSettings serializes internally with its
        # own lock, so concurrent updates from worker threads are safe.
        entry = await asyncio.to_thread(
            state.notification_channel_settings.update,
            channel,
            muted=muted,
            priority=priority if has_priority and priority is not None else None,
            clear_priority=has_priority and priority is None,
            deliver_to=deliver_to,
            deliver_min_priority=deliver_min_priority,
        )
    except ChannelSettingsError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    state.broadcast_ws("notification_channel_settings", {"channel": channel, "settings": entry})
    return web.json_response({"ok": True, "channel": channel, "settings": entry})


def _is_question(note: dict[str, Any]) -> bool:
    """Whether *note* asks for an answer: an approval, a step's question or a choice."""
    from kiro_crew.notifications.settings import PROTECTED_CHANNELS

    return note.get("channel") in PROTECTED_CHANNELS or any(
        note.get(field) for field in ("approval_id", "kas_ask", "offers_choices")
    )


async def api_notification_mute(request: web.Request) -> web.Response:
    """POST /api/notifications/mute: stop hearing about one kind of note.

    Body ``{"ts": str}``. The kind is the channel of the stored note *ts*, read here, so
    a caller names a note it was shown and never a channel. It sets what Settings >
    Notifications shows for that channel, where it is turned on again, and marks the
    channel's unread notes read; questions among them stay. A note that asks for an
    answer is refused with 400 ``not_mutable``. 500 ``persist_failed`` when either write
    failed; the same call again finishes it. Answers ``{"ok", "channel"}``.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "notifications.mute")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    ts = body.get("ts")
    if not isinstance(ts, str) or not ts:
        return web.json_response({"error": "ts is required", "code": "ts_required"}, status=400)
    refused = _refuse_owner_only_note(request, state, ts, "notifications.mute")
    if refused is not None:
        return refused
    note = next((n for n in state._notification_log if n.get("ts") == ts), None)
    if note is None:
        return web.json_response({"error": "no such note", "code": "note_not_found"}, status=404)
    channel = note.get("channel")
    if (
        not isinstance(channel, str)
        # The channel settings write refuses a longer name, so it could not be turned on again.
        or not 0 < len(channel) <= 256
        or _is_question(note)
    ):
        return web.json_response(
            {"error": "this note cannot be muted", "code": "not_mutable"}, status=400
        )
    try:
        entry = await asyncio.to_thread(
            state.notification_channel_settings.update, channel, muted=True
        )
    except OSError:
        return _persist_failed()
    state.broadcast_ws("notification_channel_settings", {"channel": channel, "settings": entry})
    acked = await state.acknowledge_visible_notifications(
        lambda n: n.get("channel") != channel or _is_question(n)
    )
    if acked is None:
        # The kind is muted, but its notes are still listed; the same call again finishes.
        return _persist_failed()
    return web.json_response({"ok": True, "channel": channel})


async def api_notification_dnd_get(request: web.Request) -> web.Response:
    """GET /api/notifications/dnd — ``{"until": epoch seconds | null, "manual": bool}``.

    ``until`` is the end of a timed Do Not Disturb, null when it is off (including
    once its end time has passed) or manual; ``manual`` is true while it is on
    until someone turns it off. Readable like ``GET /api/notifications/channels``.
    """
    state: DashboardState = request.app["state"]
    return web.json_response(state.notification_dnd.view())


async def api_notification_dnd_put(request: web.Request) -> web.Response:
    """PUT /api/notifications/dnd — start or end the gateway's Do Not Disturb.

    Body: ``{"until": epoch seconds}`` (timed), ``{"until": null}`` (off) or
    ``{"manual": true}`` (on until turned off). Any other body, both keys at
    once included, and an end time that is not a number, is not in the future or
    is too far ahead, is refused with 400 ``invalid_until``. Gated like the
    channel settings write: the owner or a teammate, never another session.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller
    from kiro_crew.notifications.dnd import DndError

    denied = await require_owner_for_dashboard_caller(request, "notifications.dnd")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON body", "code": "invalid_json"}, status=400)
    keys = set(body) if isinstance(body, dict) else None
    if not (keys == {"until"} or (keys == {"manual"} and body["manual"] is True)):
        return web.json_response(
            {
                "error": 'body must be {"until": epoch seconds}, {"until": null} or {"manual": true}',
                "code": "invalid_until",
            },
            status=400,
        )
    dnd = state.notification_dnd
    try:
        # Both setters persist via atomic_write (blocking file I/O): keep them off the loop.
        if keys == {"manual"}:
            await asyncio.to_thread(dnd.set_manual)
        else:
            await asyncio.to_thread(dnd.set, body["until"])
    except DndError as exc:
        return web.json_response({"error": str(exc), "code": "invalid_until"}, status=400)
    # Read on the loop, not the setter's snapshot: an overlapping PUT may have stored since.
    view = dnd.view()
    state.broadcast_ws("notification_dnd", view)
    return web.json_response(view)


def _audit_bot_rule(request: web.Request, operation: str, outcome: str, resources: str) -> None:
    """One SEL row for a learned-rule route: the Bot, the source and the answer, never note text."""
    try:
        _sel().log_api_access(
            caller=str(request.get("user") or "unknown"),
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=resources,
        )
    except Exception:  # noqa: BLE001 -- the audit never changes the answer
        logger.debug("SEL audit for %s failed", operation, exc_info=True)


async def _bot_rule_refusal(request: web.Request, operation: str) -> web.Response | None:
    """403 ``owner_only`` outside the owner gate or from a relayed pane, else ``None``.

    The shared gate admits the owner and an admitted teammate, and audits every other
    caller it refuses. A relayed pane presents the owner's session, so this route refuses
    and audits it separately.
    """
    from kiro_crew.dashboard.handlers._shared import (
        _owner_denial_response,
        require_owner_dashboard_request,
    )
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        return denied
    if not relayed_by_pane(request):
        return None
    await asyncio.to_thread(_audit_bot_rule, request, operation, "denied", "relayed_pane")
    return _owner_denial_response(
        request, "A relayed pane cannot teach Bot note rules.", "owner_only"
    )


async def api_notification_feedback(request: web.Request) -> web.Response:
    """POST /api/notifications/feedback: an answer on a Bot's note that can teach.

    Body ``{"ts": str, "answer": "sooner" | "later" | "not_needed"}``. The Bot and the
    source are the stored note's ``learn_bot`` and ``channel``, never the body's.
    Answers ``{"ts", "feedback", "rule"}``, where ``rule`` is the rule this answer made
    or replaced, else ``null``. Refused with 403 ``owner_only`` outside the owner gate
    or from a relayed pane, 400 ``invalid_answer``, 409 ``feedback_off`` while
    ``dashboard.note_feedback`` is off, 404 ``not_found``, 400 ``not_learnable`` for a
    note with no ``learn_bot`` or whose ``source`` is not ``system``, 409
    ``store_unreadable`` while the rule file cannot be read (nothing changes), and 500
    ``persist_failed``. When the store counted the answer and the note then could not
    take it (gone, or not saved), the answer stays counted, and a rule it made is
    audited and announced as on success.
    """
    from kiro_crew.notifications import bot_rules

    refused = await _bot_rule_refusal(request, "notification_feedback")
    if refused is not None:
        return refused
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    ts, answer = body.get("ts"), body.get("answer")
    if not isinstance(ts, str) or not ts or answer not in bot_rules.ANSWERS:
        return web.json_response(
            {
                "error": 'send {"ts": string, "answer": "sooner" | "later" | "not_needed"}',
                "code": "invalid_answer",
            },
            status=400,
        )

    def _feedback_off() -> web.Response:
        return web.json_response(
            {"error": "Learning from answers is off.", "code": "feedback_off"}, status=409
        )

    if not bot_rules.feedback_on():
        return _feedback_off()

    def _not_found() -> web.Response:
        return web.json_response(
            {"error": "No notification has that timestamp.", "code": "not_found"}, status=404
        )

    def _not_learnable() -> web.Response:
        return web.json_response(
            {"error": "This notification cannot teach a rule.", "code": "not_learnable"},
            status=400,
        )

    state: DashboardState = request.app["state"]
    # One answer at a time, from reading the note's answer until the note holds the
    # new one: a second answer is then counted against the answer the note shows.
    async with state.notification_bot_rules.answering:
        if not bot_rules.feedback_on():
            return _feedback_off()
        note = next((held for held in state._notification_log if held.get("ts") == ts), None)
        if note is None:
            return _not_found()
        bot, source = note.get("learn_bot"), note.get("channel")
        # An older version may have stored an app note carrying learn_bot from its meta.
        if (
            note.get("source") != "system"
            or not isinstance(bot, str)
            or not bot
            or not isinstance(source, str)
        ):
            return _not_learnable()
        try:
            # The store first: it alone decides which answers count, from the note's answer.
            rule = await asyncio.to_thread(
                state.notification_bot_rules.record_answer,
                bot,
                source,
                ts,
                answer,
                note.get("feedback"),
            )
        except bot_rules.BotRuleError:
            return _not_learnable()
        except bot_rules.BotRulesUnreadable:
            return _rules_unreadable()
        except OSError:
            logger.warning("could not save the answer on a Bot note", exc_info=True)
            return _persist_failed()
        written = await state.set_notification_feedback(ts, answer)
    made = f" rule={rule['rule']}" if rule is not None else ""
    resources = f"bot={bot} source={source} answer={answer}{made}"
    # The store counted the answer above, so a rule it made is in force whether or
    # not the note took the answer: it is audited, and every open view is told.
    if written:
        outcome = "ok"
    else:
        outcome, resources = "error", resources + (
            " note=gone" if written is None else " note=unsaved"
        )
    await asyncio.to_thread(_audit_bot_rule, request, "notification_feedback", outcome, resources)
    if rule is not None:
        state.broadcast_ws_owners("notification_bot_rules", {})
    if written is None:
        return _not_found()
    if not written:
        return _persist_failed()
    return web.json_response({"ts": ts, "feedback": answer, "rule": rule})


def _named_bot_rules(rules: list[dict]) -> list[dict]:
    """*rules*, each with ``name``: the label its Bot is shown by, ``None`` for a gone Bot.

    Blocking: the live config, or a disk read before the watcher holds one.
    """
    from kiro_crew.agent_files import member_label
    from kiro_crew.eventlog_hooks import member_name_for_slug

    if not rules:
        return []
    cfg = live.current(KiroCrewConfig(), log_prefix="Bot note rules")
    named = []
    for rule in rules:
        name = member_name_for_slug(cfg, rule["bot"])
        label = member_label(name, cfg.agents.get(name)) if name else None
        named.append({**rule, "name": label})
    return named


async def api_notification_bot_rules_get(request: web.Request) -> web.Response:
    """GET /api/notifications/bot-rules: ``{"rules": [{"bot", "name", "source", "rule", ...}]}``.

    Each learned rule, with ``since``, ``from`` (the two notes that made it) and its
    ``id``. The owner gate admits the owner or an admitted teammate and refuses app
    tokens, internal callers and other dashboard sessions. Answers 409
    ``store_unreadable`` while the rule file is there but cannot be read; an absent
    file lists no rules.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "notifications.bot_rules")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    store = state.notification_bot_rules
    # Reads the file first while no read has succeeded, as the switch may be off.
    if not await asyncio.to_thread(store.load):
        return _rules_unreadable()
    rules = await asyncio.to_thread(_named_bot_rules, store.rules())
    return web.json_response({"rules": rules})


async def api_notification_bot_rules_delete(request: web.Request) -> web.Response:
    """DELETE /api/notifications/bot-rules, Undo: remove the displayed rule and answers.

    Body ``{"bot", "source", "id"}``; answers ``{"removed": bool}``, with false and
    no change when the pair's current rule is not the instance named. The owner gate
    admits the owner or an admitted teammate; a relayed pane is refused. Answers 400
    ``invalid_rule`` for a malformed rule identity, 409 ``store_unreadable`` while the
    rule file cannot be read, 500 ``persist_failed`` when the write fails. Works
    whether learning is on or off.
    """
    from kiro_crew.notifications import bot_rules

    refused = await _bot_rule_refusal(request, "notification_bot_rule")
    if refused is not None:
        return refused
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    bot, source = body.get("bot"), body.get("source")
    state: DashboardState = request.app["state"]
    try:
        removed = await asyncio.to_thread(
            state.notification_bot_rules.remove,
            bot,
            source,
            body.get("id"),
        )
    except bot_rules.BotRuleError as exc:
        return web.json_response({"error": str(exc), "code": "invalid_rule"}, status=400)
    except bot_rules.BotRulesUnreadable:
        return _rules_unreadable()
    except OSError:
        logger.warning("could not remove a Bot note rule", exc_info=True)
        return _persist_failed()
    if removed:
        resources = f"bot={bot} source={source}"
        await asyncio.to_thread(_audit_bot_rule, request, "notification_bot_rule", "ok", resources)
        state.broadcast_ws_owners("notification_bot_rules", {})
    return web.json_response({"removed": removed})
