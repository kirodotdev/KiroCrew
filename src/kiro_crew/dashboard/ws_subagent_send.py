"""How the ``subscribe_subagents`` reconnect replay reaches one socket.

``ws.py`` builds the replay frames; this module filters them through the owner
and per-slot scope gates, packages them, and sends the end-of-replay marker and
the per-slot note of what the durable fold's cap cut.
``ws.py`` re-exports every name here, so callers keep importing from it.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew.dashboard import redaction_audience
from kiro_crew.dashboard.app_credential_cutoff import closed_for_lapsed_credential

# Reconnect replay: more subagent frames than this collapse into ONE
# subagent_snapshot_batch frame (scale plumbing — a per-agent burst at
# 60-100 agents saturates the socket the moment a client reconnects).
SUBAGENT_REPLAY_BATCH_THRESHOLD = 8


def _subagent_replay_has_owner(frame: object) -> bool:
    """Whether a replay frame names the chat that owns the subagent.

    ``spawn_run`` can continue in degraded mode when caller identity cannot be
    resolved, leaving ``parent_session_key == ""``. Such a run is visible in the
    global spawn inventory, but it has no session-scoped destination. Sending an
    empty ``slot`` to a chat client is unsafe: older reducers interpreted it as
    the currently active slot, so a fresh popout adopted unrelated agents.
    """
    if not isinstance(frame, dict):
        return False
    data = frame.get("data")
    if not isinstance(data, dict):
        return False
    slot = data.get("slot")
    return isinstance(slot, str) and bool(slot.strip())


def _ticks_pending(ws: Any, state: Any) -> bool:
    """True when, as this dashboard socket's replay starts, the coalescer may send a
    newer tick: the replay then goes as one batch ahead of it (an app socket keeps the
    per-frame send). Judged once: a replay crossing the threshold keeps per-frame order.

    shortcut: relies on aiohttp sending in call order (3.13's send lock; setup.cfg allows
    3.9+, as the 9+ frame batch does): raise the floor if an older one lets ticks pass.
    """
    coalescing = getattr(getattr(state, "subagent_coalescer", None), "coalescing", None)
    dashboard = bool(ws.get("_is_dashboard_user", False))
    return dashboard and callable(coalescing) and coalescing() is True


async def _send_subagent_replay(ws: Any, state: Any, frames: list[dict]) -> None:
    """Send replay *frames* to *ws* through the same gates the live frames take.

    Per-slot scope gate on the reconnect replay. The broadcast chokepoint covers
    live events, but this replay writes to the socket directly, so it must apply
    the same check. Dashboard users pass through ``_ws_client_allowed``
    unconditionally.

    Ownership is a separate prerequisite: an unresolved parent produces
    ``slot: ''``. That run remains visible through the global spawn inventory, but
    there is no chat authorized to adopt it. Filtered before batching so even an
    older client with an empty-slot fallback never receives the orphan as
    session-scoped state.
    """
    frames = [
        _f
        for _f in frames
        if _subagent_replay_has_owner(_f)
        and state._ws_client_allowed(ws, str(_f.get("type", "")), _f.get("data", {}))
    ]
    try:
        if (frames and _ticks_pending(ws, state)) or len(frames) > SUBAGENT_REPLAY_BATCH_THRESHOLD:
            # ``subagent_snapshot_batch`` is deliberately absent from every
            # ws_event_scope table: it is delivery packaging for frames THIS socket
            # is already cleared for (filtered item-by-item above), never a
            # broadcast. Routing it through the gate would reject it as an unknown
            # event and cost the app its whole replay, so keep this send and the
            # per-item filter together.
            await _send_frame(
                ws, state, {"type": "subagent_snapshot_batch", "data": {"items": frames}}
            )
        else:
            for _frame in frames:
                # Judged per frame, as each send yields; the close ends the replay.
                if await closed_for_lapsed_credential(ws):
                    break
                await _send_frame(ws, state, _frame)
    except Exception:
        # A failed send ends this replay early; the caller still sends the end marker next.
        pass


async def _send_frame(ws: Any, state: Any, frame: dict) -> None:
    """Send one replay *frame*, through ``redaction_audience.for_socket`` to a socket
    that is not the owner's.

    A direct send, so not the hub's chokepoint, which sends a live frame the same way
    whatever the setting reads: with it off such a socket gets the frame redacted in
    full.
    """
    owners = getattr(state, "_owner_ws_clients", None) or ()
    if redaction_audience.socket_reads_as_owner(ws, owners):
        await ws.send_json(frame)
        return
    shown = redaction_audience.for_socket(ws, json.dumps(frame), owner=False)
    if shown is not None:
        await ws.send_str(shown)


async def send_subagent_replay_done(ws: Any, ws_app: str | None) -> None:
    """Mark the end of the in-memory replay, for a dashboard socket only.

    The dashboard keeps the cards it held across the reconnect and reconciles
    each replayed run into its card; on this marker it drops the held cards the
    replay did not name (a run a restarted gateway does not know). Below the
    batch threshold nothing else marks the end. The durable fold runs later on
    the socket's replay queue and its ``subagent_done`` frames add cards of their
    own. An app socket (*ws_app* set) never receives it: no ws_event_scope table
    names it.
    """
    if ws_app:
        return
    try:
        await ws.send_json({"type": "subagent_replay_done", "data": {}})
    except Exception:
        # A failed send of the end marker is dropped; nothing after it depends on it.
        pass


async def send_subagent_replay_truncated(
    ws: Any, state: Any, cut: dict[str, dict], owners: dict[str, str]
) -> None:
    """Tell a dashboard socket, per slot, how many finished runs the fold's cap cut.

    *cut* is what ``read_fold_subagent_records`` tallied and *owners* the slot owners
    the cap was sized under. A slot that closed, or that another app owns now, is
    left out: the count describes runs of an owner the slot does not have now.
    """
    slots = {}
    for slot_key, entry in cut.items():
        slot = state.get_slot(slot_key)
        if slot is None or str(getattr(slot, "_app", "") or "") != owners.get(slot_key):
            continue
        if entry["n"] > 0 or entry["at_least"]:
            slots[slot_key] = {"n": entry["n"], "at_least": entry["at_least"]}
    if not slots:
        return
    try:
        await _send_frame(
            ws, state, {"type": "subagent_replay_truncated", "data": {"slots": slots}}
        )
    except Exception:
        # A failed send loses only the note; the cards already went out.
        pass
