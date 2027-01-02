"""Scale plumbing for sub-agent dashboard events (60-100 agents).

At small spawn counts every sub-agent event is forwarded to the dashboard as
an individual WS frame — fine for 3 agents, a socket-saturating flood for
60-100 (each agent streams chunk/tool/stalled deltas concurrently, and every
frame triggers a client dispatch + re-render).

``SubagentEventCoalescer`` sits between the gateway's ``_subagent_event``
callback and ``DashboardState``:

- **Below the activation threshold** (``active_count <= threshold``, default
  8) every event passes through unchanged — small spawns behave byte-identical
  to today.
- **Above the threshold**, high-frequency delta events (``subagent_tool``,
  ``subagent_stalled``, ``subagent_retrying``) are buffered per agent (latest
  state wins) and flushed on a ~1s tick as ONE ``subagent_batch_update`` frame
  ``{updates: [{id, slot, ...merged extras}, ...]}`` broadcast to all clients.
  A tool-title refinement never merges with a frame of another call: it renames
  the buffered call it refines, or the buffered entry is sent first.
  ``subagent_chunk`` text, and ``subagent_thinking`` reasoning beside it, is
  buffered per agent (append-concatenated, bounded) and flushed on the same
  tick as ONE ``subagent_batch_chunks`` frame
  ``{chunks: [{id, slot, text, thinking?}, ...]}`` to subagent subscribers only
  — preserving the existing heavy-data routing split.
  A ``subagent_tool_result`` decorates the card row its ``tool_call_id`` names,
  so it is never merged. One for an agent with a buffered delta waits behind it
  (arrival order, bounded) and is sent to subagent subscribers with the next
  flush, after its ``subagent_batch_update``; any other passes through.
- **Lifecycle events are NEVER coalesced**: ``subagent_spawn``,
  ``subagent_done``, ``subagent_recovering``, ``subagent_injection_failed``,
  ``spawn_batch_started``, and ``batch_finished`` always pass through
  immediately (they flip truth values the UI and slots-stream key on).

On the transition back below the threshold any buffered state is flushed so
nothing is stranded. ``close()`` flushes and cancels the tick task.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable

logger = logging.getLogger(__name__)

# Delta events eligible for coalescing (latest-state-wins per agent).
_COALESCABLE = frozenset({"subagent_tool", "subagent_stalled", "subagent_retrying"})
# Per-agent buffered chunk text cap: the UI truncates streaming text anyway;
# bounding here keeps one slow-consumer tick from accumulating unbounded text.
_CHUNK_BUF_CAP = 16_000
# Call results held behind buffered deltas until the next flush. A result
# carries up to ~6K characters, so this bounds the hold; past it the oldest goes,
# since its row can still be read back when it is opened.
_HELD_RESULTS_CAP = 256

BroadcastFn = Callable[[str, dict], None]
ActiveCountFn = Callable[[], int]


class SubagentEventCoalescer:
    """Buffer + tick-flush high-frequency subagent events at scale."""

    def __init__(
        self,
        broadcast_all: BroadcastFn,
        broadcast_subscribers: BroadcastFn,
        active_count: ActiveCountFn,
        *,
        threshold: int = 8,
        tick_secs: float = 1.0,
    ) -> None:
        self._broadcast_all = broadcast_all
        self._broadcast_subs = broadcast_subscribers
        self._active_count = active_count
        self._threshold = max(1, threshold)
        self._tick_secs = tick_secs
        # id -> {"slot": str, **latest extras}  (latest state wins)
        self._updates: dict[str, dict] = {}
        # id -> {"slot": str, "text": str, "thinking": str}  (append-concatenated)
        self._chunks: dict[str, dict] = {}
        # subagent_tool_result payloads, in arrival order, sent after the updates
        self._results: list[dict] = []
        self._tick_task: asyncio.Task | None = None  # type: ignore[type-arg]
        self._closed = False

    # ── ingestion ────────────────────────────────────────────────────

    def _active(self) -> int:
        """Active-agent count; non-int (test doubles / errors) fails open to 0
        so behavior degrades to pass-through, never to absorption."""
        try:
            n = self._active_count()
            return n if isinstance(n, int) else 0
        except Exception:
            return 0

    def handle(self, etype: str, payload: dict) -> bool:
        """Route one event. Returns True when the event was ABSORBED into a
        buffer (caller must not forward it), False when the caller should
        forward it immediately (pass-through)."""
        if self._closed:
            return False
        if etype == "subagent_tool_result":
            if self._active() <= self._threshold:
                self._flush_if_pending()
                return False
            if payload.get("id", "") not in self._updates:
                return False
            # Its call frame is buffered: the card lists the row only once the
            # batch update carrying it lands, and drops a result for no row.
            self._results.append(payload)
            del self._results[:-_HELD_RESULTS_CAP]
            self._ensure_tick()
            return True
        if etype in ("subagent_chunk", "subagent_thinking"):
            if self._active() <= self._threshold:
                self._flush_if_pending()
                return False
            buf = self._chunks.setdefault(
                payload.get("id", ""),
                {"slot": payload.get("slot", ""), "text": "", "thinking": ""},
            )
            # The agent's reasoning rides beside its text, never inside it.
            field = "text" if etype == "subagent_chunk" else "thinking"
            text = buf[field] + str(payload.get("text", ""))
            if len(text) > _CHUNK_BUF_CAP:
                text = "…(truncated)\n" + text[-(_CHUNK_BUF_CAP - 100) :]
            buf[field] = text
            self._ensure_tick()
            return True
        if etype in _COALESCABLE:
            if self._active() <= self._threshold:
                self._flush_if_pending()
                return False
            aid = payload.get("id", "")
            if etype == "subagent_tool":
                payload = self._fit_tool_frame(aid, payload)
            elif etype == "subagent_retrying" and aid in self._chunks:
                # This agent's older chunk item would clear the retrying flag.
                self._flush_if_pending()
            elif etype == "subagent_retrying" and "tool" in self._updates.get(aid, {}):
                # So would its older buffered tool: the client applies a merged entry's
                # `attempt` before its `tool`, which means work resumed. Only this
                # agent's entry goes out first; the others wait for the tick.
                self._send_updates([{"id": aid, **self._updates.pop(aid)}])
            entry = self._updates.setdefault(aid, {"slot": payload.get("slot", "")})
            # Latest state wins; merge so a tool update and a stalled update
            # for the same agent ride one entry. Incompatible fields are
            # cleared to mirror the per-event reducer semantics: tool activity
            # means the agent is WORKING again, so a stale buffered `attempt`
            # (retrying) must not survive the merge and leave the row marked
            # retrying after work resumed.
            # Retrying and stalled are one health state, so the later of the two
            # drops the earlier one: the frontend applies `attempt` before
            # `stalled` and would otherwise always show the stall.
            # A call frame drops a buffered refinement's `is_update` for the same
            # call, which would otherwise mark the call frame as a refinement.
            if etype == "subagent_tool":
                entry.pop("attempt", None)
                if not payload.get("is_update"):
                    entry.pop("is_update", None)
            elif etype == "subagent_retrying":
                entry.pop("stalled", None)
                entry.pop("idle_secs", None)
            elif etype == "subagent_stalled" and payload.get("stalled"):
                entry.pop("attempt", None)
            entry.update({k: v for k, v in payload.items() if k != "id"})
            self._ensure_tick()
            return True
        # Lifecycle / unknown event: pass through. A done/spawn/recovering
        # between ticks must not overtake this agent's buffered deltas — flush
        # first so ordering is preserved (e.g. buffered chunk text lands before
        # done, and an older buffered tool update cannot land after a
        # recovering frame and clear its retrying flag).
        if etype in ("subagent_done", "subagent_spawn", "subagent_recovering"):
            self._flush_if_pending()
        return False

    def _fit_tool_frame(self, aid: str, payload: dict) -> dict:
        """Fit a ``subagent_tool`` frame to the tool frame buffered for its agent.

        The card lists a row for a call frame and only renames one for a refinement
        (a frame marked ``is_update``), and a refinement is sent once. So a
        refinement never merges with a frame of another call: the buffered entry is
        sent on its own first, then the new frame buffers alone. A refinement of the
        buffered call frame renames it before it is sent: it goes out as the call,
        without the mark.
        """
        entry = self._updates.get(aid)
        if entry is None or "tool" not in entry:
            return payload
        refines = payload.get("is_update") is True
        if entry.get("tool_call_id") == payload.get("tool_call_id"):
            if refines and not entry.get("is_update"):
                return {k: v for k, v in payload.items() if k != "is_update"}
            return payload
        if refines or entry.get("is_update"):
            del self._updates[aid]
            self._send_updates([{"id": aid, **entry}])
        return payload

    def flush(self) -> None:
        """Send the held text now, to the sockets subscribed at this moment: a socket
        enrolled after it reads that text in its replay snapshot, not again in a tick.
        Held reasoning waits for the tick (a snapshot carries none); held updates go
        first, in a tick's order."""
        held = self._chunks
        self._chunks = {a: {**b, "thinking": ""} for a, b in held.items() if b["text"]}
        self._flush_if_pending()
        self._chunks = {a: {**b, "text": ""} for a, b in held.items() if b["thinking"]}

    def coalescing(self) -> bool:
        """True while a chunk can wait for the tick: above the threshold, or one held."""
        return not self._closed and (self._active() > self._threshold or bool(self._chunks))

    # ── flushing ─────────────────────────────────────────────────────

    def _ensure_tick(self) -> None:
        if self._tick_task is None or self._tick_task.done():
            self._tick_task = asyncio.get_event_loop().create_task(self._tick())

    async def _tick(self) -> None:
        try:
            await asyncio.sleep(self._tick_secs)
        except asyncio.CancelledError:
            return
        self._flush_if_pending()

    def _flush_if_pending(self) -> None:
        if self._updates:
            updates = [{"id": aid, **extra} for aid, extra in self._updates.items()]
            self._updates.clear()
            self._send_updates(updates)
        if self._chunks:
            chunks = [
                {"id": aid, "slot": buf["slot"], "text": buf["text"]}
                | ({"thinking": buf["thinking"]} if buf["thinking"] else {})
                for aid, buf in self._chunks.items()
                if buf["text"] or buf["thinking"]
            ]
            self._chunks.clear()
            if chunks:
                try:
                    self._broadcast_subs("subagent_batch_chunks", {"chunks": chunks})
                except Exception:
                    logger.debug("batch_chunks broadcast failed", exc_info=True)
        if self._results:
            results, self._results = self._results, []
            for result in results:
                try:
                    self._broadcast_subs("subagent_tool_result", result)
                except Exception:
                    logger.debug("tool_result broadcast failed", exc_info=True)

    def _send_updates(self, updates: list[dict]) -> None:
        try:
            self._broadcast_all("subagent_batch_update", {"updates": updates})
        except Exception:
            logger.debug("batch_update broadcast failed", exc_info=True)

    def close(self) -> None:
        """Flush remaining state and stop the tick (gateway shutdown)."""
        self._closed = True
        self._flush_if_pending()
        if self._tick_task and not self._tick_task.done():
            self._tick_task.cancel()
