"""Pull request watches on MCP events, seen and changed through :class:`AutoNudgeService`.

A watch armed with ``deliver: "events"`` (``monitor_watch``, or ``monitor_start`` on one
pull request) is a watch row of the Event service (``events.pr_watch``,
``events.pr_watch_gated``), not a loop of the service's own store. :class:`EventBridge` is
one more bridge in ``AutoNudgeService._bridges`` (``schedule_bridge.Bridge``), so every
reader that asks the service (the popover, ``monitor_inspect``, ``/api/autonudge``,
``/api/monitors``, the Automations page, the heartbeat skip) sees such a watch as it sees a
loop, and every routed writer changes it through ``events.watch_controls``:

- a typed row reads as a structured monitor (``monitor`` set, no gate);
- a gated row reads as a gated loop (``gate``, ``judge``, the message, cycles and caps).

The bridge keeps a copy of the watch rows, so its reads are sync and touch no store: read
once when the source binds (:func:`bind`), then replaced by the source on each write it
stored (:meth:`EventBridge.changed`, :meth:`EventBridge.gone`), never before. Until it is
read, :attr:`EventBridge.known` is False, and a caller that would say "nothing to stop"
says the watches are still loading, or are not running when no source is bound
(:func:`loading_note`). With MCP event subscriptions off
no source binds, nothing is in the table, and every reader answers as before.

An Event watch never takes a chat's one place (:attr:`EventBridge.holds_slot`): a chat
can hold one beside an old-engine loop, as before. The service's own loop is then the one
a slot read answers, and :func:`other_line` names the Event watch beside it. One armed
under ``channel_servers.watches_on_events`` still holds the chat for an old-engine arm
(:func:`switch_watch`): refused there, or retired by a person's replace (:meth:`retire`).
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import sys
from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, TypeVar, cast

from kiro_crew.autonudge_service.model import (
    MANUAL_STOP_REASON,
    AutoNudgeStaleBaseline,
    NudgeLoop,
)

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")

F = TypeVar("F", bound=Callable[..., Awaitable[Any]])

#: What a stop or update answer says while the watches are not read yet.
LOADING_NOTE = (
    "Watches on MCP events are still loading on this Kiro Crew, so whether this chat has "
    "one is not known yet. Try again in a moment."
)
#: What it says when MCP event subscriptions are on but their service is not running.
NOT_RUNNING_NOTE = (
    "Watches on MCP events are not running on this Kiro Crew now, so whether this chat "
    "has one cannot be read, and none can be stopped or changed here. Nothing was changed."
)


def _source() -> Any:
    """The running Event source of watch rows, or None (starting, away, or off). Read from
    ``sys.modules`` only, so asking never imports the Event service."""
    module = sys.modules.get("kiro_crew.dashboard.mcp_watch_turns")
    bound = getattr(module, "_SOURCE", None) if module is not None else None
    return bound[0] if bound else None


def _events_on() -> bool:
    from kiro_crew.dashboard.mcp_wake_held import _events_on as on

    return bool(on())


# ── the view ─────────────────────────────────────────────────────────────


def view_of(row: dict[str, Any]) -> NudgeLoop | None:
    """Watch row *row* as the loop every reader knows, or None for a row with no chat (a
    Bot's own, ``events.bot_rows``) or no watch in it."""
    from kiro_crew.events import mcp_source, pr_watch, pr_watch_gated

    raw = row.get("state")
    state: dict[str, Any] = raw if isinstance(raw, dict) else {}
    slot = str(state.get("slot") or "")
    monitor = pr_watch.watch_of(state)
    if not slot or monitor is None:
        return None
    live = not mcp_source._terminal(row) and monitor.outcome is None
    if not live and monitor.outcome is None:
        # Ended by the subscription (the server, the policy) with no outcome of its own:
        # read as a blocked stop with the row's reason, so Clear and Restart reach it.
        from kiro_crew.monitoring.models import MonitorOutcome

        monitor.outcome = MonitorOutcome.BLOCKED
        monitor.stopped_reason = str(state.get("reason") or row.get("reason") or "stopped")
    if not pr_watch_gated.is_gated(state):
        # No observation yet (a new arm, a Restart, a first poll retrying): not known.
        seen = live and monitor.last_observed_at > 0
        due = monitor.last_observed_at + monitor.cadence_secs if seen else 0.0
        return NudgeLoop(
            id=row["id"],
            slot_key=slot,
            message="",
            idle_secs=int(monitor.cadence_secs),
            active=live,
            created_ts=float(monitor.created_ts),
            stopped_reason=str(monitor.stopped_reason or ""),
            max_runtime_secs=int(monitor.budgets.max_runtime_secs),
            next_due_ts=due,
            config_generation=int(monitor.config_generation),
            approval_stalled=_stalled(slot),
            monitor=monitor,
        )
    loop = pr_watch_gated._loop_of(state)
    if loop is None:
        return None
    paused = pr_watch_gated.is_paused(state)
    held = state.get(pr_watch_gated.HELD) if pr_watch_gated.is_held(state) else None
    running = live and not paused
    last = float(state.get(pr_watch_gated.LAST_TICK) or 0)
    reason = str(monitor.stopped_reason or "") or (MANUAL_STOP_REASON if paused else "")
    return NudgeLoop(
        id=row["id"],
        slot_key=slot,
        message=loop.message,
        idle_secs=int(monitor.cadence_secs),
        max_cycles=int(loop.max_cycles),
        cycle_count=int(loop.cycle_count),
        active=running,
        last_fire_ts=float(loop.last_fire_ts),
        created_ts=float(loop.created_ts),
        max_runtime_secs=int(loop.max_runtime_secs),
        gate=True,
        judge=dict(loop.judge),
        judge_cursors=dict(loop.judge_cursors),
        judge_pr_seen=dict(loop.judge_pr_seen),
        judge_quiet_streak=int(loop.judge_quiet_streak),
        judge_wake_pending=bool(loop.judge_wake_pending),
        judge_last_verdict=dict(loop.judge_last_verdict),
        judge_recent_verdicts=list(loop.judge_recent_verdicts),
        stopped_reason=reason,
        approval_stalled=held is not None,
        approval_stalled_at=float((held or {}).get("at") or 0.0),
        consecutive_start_failures=int(loop.consecutive_start_failures),
        consecutive_failed_cycles=int(loop.consecutive_failed_cycles),
        # No tick yet: not known, as for a typed watch with no observation.
        next_due_ts=(last + monitor.cadence_secs) if running and last > 0 else 0.0,
        goal_token=goal_token(row["id"], loop.message),
        config_generation=int(monitor.config_generation),
        monitor=monitor,
    )


def _row_ended(row: dict[str, Any] | None) -> bool:
    """Whether watch *row* is gone or stopped: its subscription ended, or its monitor."""
    from kiro_crew.events import mcp_source

    view = view_of(row) if row is not None else None
    return (
        row is None
        or view is None
        or bool(mcp_source._terminal(row) or (view.monitor is not None and view.monitor.outcome))
    )


def goal_token(row_id: str, message: str) -> str:
    """What names a gated watch's message for an edit's stale check, made from its id and
    text, as a loop job's is (``scheduling.loops.goal_token``): a new message is a new
    token, so a baseline read for the old text cannot authorise a write."""
    return hashlib.sha256(f"{row_id}\0{message}".encode()).hexdigest()[:16]


def _stalled(slot: str) -> bool:
    """Whether a typed watch's chat waits on an unanswered approval
    (``mcp_watch_turns.approval_stalled``)."""
    module = sys.modules.get("kiro_crew.dashboard.mcp_watch_turns")
    stalled = getattr(module, "_STALLED", None) if module is not None else None
    return isinstance(stalled, (set, frozenset, dict)) and slot in stalled


def target_of(row: dict[str, Any]) -> str:
    """The pull request URL watch row *row* polls (a gated row's monitor names it as
    ``owner/name#N``)."""
    arguments = (row.get("source") or {}).get("arguments") or {}
    return str(arguments.get("url") or "")


# ── the bridge ───────────────────────────────────────────────────────────


class EventBridge:
    """The watch rows of the Event service, as ``schedule_bridge.Bridge``."""

    #: An Event watch does not take its chat's one place: an old-engine arm there is
    #: neither refused nor replacing it, as before (``mutations.add`` asks this).
    holds_slot = False
    #: A gated watch takes a judge brief in an edit (``schedule_bridge.update`` asks).
    takes_judge = True

    def __init__(self, svc: AutoNudgeService, find: Callable[[], Any] = _source) -> None:
        self._svc = svc
        self._find = find
        self._rows: dict[str, dict[str, Any]] = {}
        #: Rows read since the source bound; False while it starts or after it went.
        self.known = False
        #: The source bound last (:func:`bind`), None once it closed; a read of rows from
        #: any other source is dropped.
        self.binding: Any = None
        self._reseeding = False

    # -- the copy, kept by the source --------------------------------------

    def seed(self, rows: list[dict[str, Any]]) -> None:
        """Every watch row the source holds, read when it bound. Tells open popovers each
        one whose chat has no loop of the service's own."""
        from kiro_crew.events.api import SOURCE_WATCH
        from kiro_crew.events.mcp_source import source_kind

        self._rows = {row["id"]: row for row in rows if source_kind(row) == SOURCE_WATCH}
        self.known = True
        for row in list(self._rows.values()):
            self._tell("updated", view_of(row))

    def changed(self, row: dict[str, Any]) -> None:
        """The source stored *row*: the copy takes it, and the change is told."""
        before = self._rows.get(row["id"])
        self._rows[row["id"]] = row
        # No ``expired``: the stop notice is the Event source's own (``stop_notice``), and
        # an observer of ``expired`` would tell the owner a second time.
        self._tell("created" if before is None else "updated", view_of(row))

    def gone(self, row_id: str) -> None:
        """The source deleted row *row_id*."""
        before = self._rows.get(row_id)
        # Told while still in the copy, so :meth:`own_loop_went` knows it for this one's.
        self._tell("removed", view_of(before) if before else None)
        self._rows.pop(row_id, None)

    def armed_interval(self, loop_id: str) -> int:
        """The interval watch *loop_id* was armed with (``watch_controls.armed_interval``)."""
        from kiro_crew.events import watch_controls

        row = self._rows.get(loop_id)
        return watch_controls.armed_interval(row) if row is not None else 0

    def switch_keys(self, loop_id: str) -> dict[str, Any]:
        """What watch *loop_id*'s state says of ``channel_servers.watches_on_events``: its
        ``under_switch`` and ``chat_mode`` marks, which a Restart of it keeps."""
        from kiro_crew.dashboard.watches_on_events import CHAT_MODE, UNDER_SWITCH

        state = (self._rows.get(loop_id) or {}).get("state") or {}
        return {key: state[key] for key in (UNDER_SWITCH, CHAT_MODE) if key in state}

    def made_by(self, loop_id: str) -> str:
        """The session that armed watch *loop_id*, else ""."""
        row = self._rows.get(loop_id)
        return str(row.get("made_by") or "") if row is not None else ""

    async def ended_cadence(self, loop_id: str, cadence_secs: int) -> NudgeLoop | None:
        """An ended typed watch keeps *cadence_secs* (``watch_controls.ended_cadence``)."""
        from kiro_crew.events import watch_controls

        row = await watch_controls.ended_cadence(self._running(), loop_id, cadence_secs)
        return view_of(row) if row is not None else None

    async def refresh(self, loop_id: str) -> NudgeLoop | None:
        """Read watch *loop_id* again from the running source, after a write this bridge
        did not make through a step (a re-arm): the copy takes it."""
        source = self._find()
        if source is None:
            return None
        row = await asyncio.to_thread(source._events.get, loop_id)
        if row is None:
            self.gone(loop_id)
            return None
        self.changed(row)
        return view_of(row)

    def told(self, row_id: str, row: dict[str, Any] | None) -> None:
        """The source stored watch row *row_id* as *row*, or deleted it (None)
        (``WatchRows.watch_view``). Before the rows were read, the first word starts
        their read again (:meth:`reseed`), which sees this write too."""
        if not self.known:
            self._reseed_soon()
        elif row is None:
            self.gone(row_id)
        else:
            self.changed(row)

    def _reseed_soon(self) -> None:
        if self._reseeding:
            return
        source = self._find()
        if source is None:
            return
        self._reseeding = True
        try:
            task = asyncio.ensure_future(self.reseed(source))
        except RuntimeError:
            self._reseeding = False
            return
        self._svc._inflight_adds.add(task)
        task.add_done_callback(self._svc._inflight_adds.discard)

    async def reseed(self, source: Any) -> bool:
        """Read every watch row of *source* again; whether the copy is known now."""
        from kiro_crew.events.api import SOURCE_WATCH

        try:
            rows = await asyncio.to_thread(source._events.rows_of_kind, SOURCE_WATCH)
        except Exception:  # noqa: BLE001 - unread stays "not known", never "none"
            logger.warning("AutoNudge: the watches on MCP events could not be read", exc_info=True)
            return False
        finally:
            self._reseeding = False
        if self._find() is source:
            self.seed(rows)
        return self.known

    def unbound(self) -> None:
        """The source closed: nothing is known until it binds again. No frame is sent: an
        open popover keeps what it shows until its next read, as on a gateway stop."""
        self._rows = {}
        self.known = False
        self.binding = None

    def _tell(self, event: str, view: NudgeLoop | None) -> None:
        if view is None or self._svc.get_by_slot(view.slot_key) is not None:
            # The loop holding the chat's place (its own, or one on the schedule) is what
            # its popover shows; this one is named beside it.
            return
        self._svc._emit(event, view)

    def own_loop_went(self, event: str, loop: NudgeLoop | None) -> None:
        """An observer of the service: once the chat's own loop is removed, its Event
        watch is what the popover shows, told now so no reload is needed."""
        if event != "removed" or loop is None or loop.id in self._rows:
            return
        view = self.by_slot(loop.slot_key)  # _tell skips it while a loop holds the place
        if view is not None:
            self._tell("updated", view)

    # -- reads ------------------------------------------------------------

    def target(self, loop_id: str) -> str:
        """The pull request URL of watch *loop_id*, else ""."""
        row = self._rows.get(loop_id)
        return target_of(row) if row is not None else ""

    def _view(self, row_id: str) -> NudgeLoop | None:
        row = self._rows.get(row_id)
        return view_of(row) if row is not None else None

    def by_id(self, loop_id: str) -> NudgeLoop | None:
        return self._view(loop_id)

    def by_slot(self, slot_key: str) -> NudgeLoop | None:
        """The watch of the chat whose tab is *slot_key*: the one running, else the last."""
        views = [view for view in self.views() if view.slot_key == slot_key]
        views.sort(key=lambda view: view.created_ts)
        return next((view for view in views if view.active), views[-1] if views else None)

    def views(self) -> list[NudgeLoop]:
        return [view for view in map(view_of, self._rows.values()) if view is not None]

    # -- writes -----------------------------------------------------------

    def _running(self) -> Any:
        source = self._find()
        if source is None:
            raise RuntimeError("watches on MCP events are not running now")
        return source

    async def _change(
        self, loop_id: str, build: Callable[[dict[str, Any]], Any], *, ended: bool = False
    ) -> NudgeLoop | None:
        """The view after one stored step; None when the row is gone, or ended and the
        step is not one an ended row takes: a refusal never reads as done."""
        from kiro_crew.events import watch_controls

        stored = await watch_controls.change(self._running(), loop_id, build, ended=ended)
        return view_of(stored) if stored is not None else None

    def _ended(self, loop_id: str) -> bool:
        return _row_ended(self._rows.get(loop_id))

    async def _keeps_its_subject(self, view: NudgeLoop, edits: Mapping[str, Any]) -> None:
        """Refuse, in words, a new message or brief that aims the gated watch *view* at
        another pull request, at none the arm could resolve, or at a session: the row
        polls the pull request it was armed on, so such an edit is a new watch. Judged as
        the arm judges a new one (``_gated_initial``): the message and the brief together,
        through ``infer_subject`` and ``names_a_session``. A message that names no pull
        request keeps the watch on its own."""
        from kiro_crew.autonudge_service.subject import (
            _judge_pr_targets,
            infer_subject,
            read_session_texts,
        )
        from kiro_crew.monitoring import gated_rules as rules
        from kiro_crew.probes import GH_PR, targets

        # Read, never stored: the edit itself redacts what it keeps (``gated_edited``).
        message = str(edits.get("message", view.message) or "").strip()
        judge = edits["judge"] if "judge" in edits else (dict(view.judge) or None)
        url = self.target(view.id)
        new_watch = f"Stop this watch and arm a new one for that: this one stays on {url}."
        if rules.names_a_session(message, judge):
            raise ValueError(
                "a watch on MCP events reads only its pull request, and the message or the "
                f"judge brief names a session. {new_watch}"
            )
        if not targets.names_pull_request(message) and not _judge_pr_targets(judge):
            from kiro_crew.dashboard.watches_on_events import under_switch

            if not under_switch((self._rows.get(view.id) or {}).get("state")):
                return
            # Armed under the switch, it may go back to today's engine, which finds its pull
            # request only in the message or the judge brief: one of them keeps naming it.
            raise ValueError(f"{LINK_KEPT_PREFIX}{url}. {LINK_KEPT_FIX}")
        texts = await asyncio.to_thread(read_session_texts, message, view.slot_key)
        found = infer_subject(message, judge, slot_key=view.slot_key, session_texts=texts)
        watched = view.monitor.target if view.monitor is not None else ""
        if (
            found is not None
            and found.kind == GH_PR
            and found.subject == watched
            and found.host_key in ("default", "github.com")
        ):
            return
        named = f"names {found.subject}" if found is not None else "names no single pull request"
        raise ValueError(
            f"this watch on MCP events watches {url}, and the new message or judge brief "
            f"{named}. An edit does not move a watch. {new_watch}"
        )

    async def update(self, loop_id: str, patch: dict[str, Any]) -> NudgeLoop | None:
        """An edit, Pause or Resume of a gated watch (``mutations.update``)."""
        from kiro_crew.events import watch_controls as controls

        view = self.by_id(loop_id)
        if view is None:
            return None
        if str(patch.get("banner") or "").strip():
            raise ValueError("a watch on MCP events shows its wake, not a banner")
        if not view.gate:
            if patch.get("active") is False:
                return await self.stop_monitor(loop_id, by_agent=False)
            raise ValueError("a monitor watch is changed with monitor_update")
        edits = {
            name: patch[name]
            for name in ("message", "idle_secs", "max_cycles", "max_runtime_secs", "judge")
            if patch.get(name) is not None
        }
        if self._ended(loop_id):
            if edits or patch.get("active") is True:
                # An ended watch is armed again, not revived by an edit: say so, never
                # answer the edit as done.
                raise ValueError(
                    "this watch on MCP events has ended; arm it again to watch its pull " "request"
                )
            return view  # Paused already, as an ended loop's pause changes nothing.
        if "judge" in edits:
            # Scrubbed as the arm scrubs it, through the facade tests patch.
            from kiro_crew import autonudge as seams

            edits["judge"] = dict(seams.scrubbed_judge_spec(dict(edits["judge"])) or {})
        if "message" in edits or "judge" in edits:
            await self._keeps_its_subject(view, edits)
        token = patch.get("expect_fingerprint")
        if edits:

            async def edited(row: dict[str, Any]) -> Any:
                now_view = view_of(row)
                if token is not None and (now_view is None or token != now_view.goal_token):
                    # Taken again under the row's lock: two editors of one read cannot
                    # both write.
                    raise AutoNudgeStaleBaseline(loop_id)
                try:
                    return controls.gated_edited(row["state"], **edits)
                except controls.Refused as refused:
                    raise ValueError(str(refused)) from refused

            changed = await self._change(loop_id, edited)
            if changed is None:
                raise ValueError("this watch on MCP events ended before the edit landed")
            view = changed
        if patch.get("active") is False:

            async def paused(row: dict[str, Any]) -> Any:
                return controls.gated_paused(row["state"], now=controls.now())

            view = await self._change(loop_id, paused) or view
        elif patch.get("active") is True:
            fresh = patch.get("fresh_run") is True

            async def resumed(row: dict[str, Any]) -> Any:
                return controls.gated_resumed(row["state"], fresh_run=fresh, now=controls.now())

            resumed_view = await self._change(loop_id, resumed)
            if resumed_view is None:
                raise ValueError("this watch on MCP events ended before it was resumed")
            view = resumed_view
        return view

    async def remove(self, loop_id: str, reason: str, detail: str = "") -> NudgeLoop | None:
        """Delete the watch with everything it still owed (``mutations.remove``)."""
        from kiro_crew.events import watch_controls

        row = self._rows.get(loop_id)
        view = view_of(row) if row is not None else None
        if row is None or view is None:
            return None
        if not await watch_controls.cleared(self._running(), row):
            if await asyncio.to_thread(self._running()._events.get, loop_id) is None:
                self.gone(loop_id)  # Deleted elsewhere: the copy lets go of it too.
            return None
        # The delete told the copy itself (``McpSource._end``), read back from the store.
        return view

    async def retire(self, loop_id: str) -> bool:
        """An old-engine arm replaced watch *loop_id*: only one armed under
        ``channel_servers.watches_on_events`` (:func:`switch_watch`), which is deleted as a
        replaced loop is. Any other watch sits beside the old engine's loop
        (:attr:`holds_slot`), so this says no."""
        from kiro_crew.dashboard.watches_on_events import under_switch

        row = self._rows.get(loop_id)
        if row is None or not under_switch(row.get("state")):
            return False
        return await self.remove(loop_id, "replaced") is not None

    async def fire_now(self, loop_id: str) -> tuple[NudgeLoop | None, str, int]:
        from kiro_crew.events import watch_controls as controls

        view = self.by_id(loop_id)
        if view is None:
            return None, "loop not found", 404
        if not view.gate:
            return None, "structured monitors are fired by their own checks", 409
        if not view.active:
            return None, "loop is not active", 409
        source = self._running()
        if view.approval_stalled:
            # A press is a person back in the chat: the approval hold goes first, as the
            # fire route releases a loop's (``release_approval_hold``).
            _changed, complete = await source.hold_watches(view.slot_key, hold=False)
            turns = sys.modules.get("kiro_crew.dashboard.mcp_watch_turns")
            if turns is not None:
                turns.released_by_hand(view.slot_key, complete=complete)  # And its note.
        fired: list[bool] = []

        async def run(row: dict[str, Any]) -> Any:
            step = await controls.gated_fired(
                row["state"], now=controls.now(), compose=getattr(source, "_compose_wake", None)
            )
            fired.append(step is not None)
            return step

        stored = await controls.change(source, loop_id, run)
        if stored is None:
            return None, "loop is not active", 409
        if not fired or not fired[0]:
            return None, "loop is already firing", 409
        return (view_of(stored) if stored else self.by_id(loop_id)), "", 200

    # The Event service counts its own wakes' turns, holds and failures
    # (``dashboard.mcp_watch_turns``); the loop's producers have nothing to add.

    async def release(self, slot_key: str, *, arm: bool) -> bool:
        return False

    def hold(self, slot_key: str) -> None:
        return None

    def start_failed(self, slot_key: str) -> None:
        return None

    async def failed(self, loop_id: str, *, spent_limit: bool = False) -> None:
        return None

    def landed(self, slot_key: str) -> None:
        return None

    # -- the structured monitor's verbs (``monitor_records``) ---------------

    async def stop_monitor(
        self, loop_id: str, *, by_agent: bool, reason: str = ""
    ) -> NudgeLoop | None:
        """A typed watch's stop, kept for inspection (``stop_monitor``); a gated watch is
        deleted, as its loop is removed."""
        from kiro_crew.events import watch_controls as controls

        view = self.by_id(loop_id)
        if view is None:
            return None
        if view.gate:
            return await self.remove(loop_id, "agent_stop" if by_agent else "manual")

        async def stopped(row: dict[str, Any]) -> Any:
            # Chosen from the row as stored, under its lock: a Restart may have armed it.
            if not _row_ended(row):
                return controls.typed_stopped(
                    row["state"], by_agent=by_agent, reason=reason, now=controls.now()
                )
            # An ended record keeps who stopped it, as on the loop; a person's stop over
            # the agent's own says a person stopped it.
            return None if by_agent else controls.typed_stop_promoted(row["state"])

        after = await self._change(loop_id, stopped, ended=True)
        return after if after is None or not after.active else None  # Never a live "stopped".

    async def update_monitor(
        self,
        loop_id: str,
        *,
        cadence_secs: int | None = None,
        wake_instructions: str | None = None,
        budget_patch: dict[str, int] | None = None,
    ) -> NudgeLoop | None:
        """A typed watch's edit (``update_monitor``). Raises ``ValueError`` in words."""
        from kiro_crew.events import watch_controls as controls

        async def edited(row: dict[str, Any]) -> Any:
            try:
                return controls.typed_edited(
                    row["state"],
                    cadence_secs=cadence_secs,
                    wake_instructions=wake_instructions,
                    budget_patch=budget_patch,
                )
            except controls.Refused as refused:
                raise ValueError(str(refused)) from refused

        return await self._change(loop_id, edited) if self.by_id(loop_id) else None

    async def clear(self, loop_id: str) -> bool:
        """Clear a stopped typed watch (``clear_terminal_monitor``): only while it is still
        stopped, checked under the lock the delete takes."""
        from kiro_crew.events import watch_controls

        view = self.by_id(loop_id)
        if view is None or view.active:
            return False
        # The delete tells the copy itself (``McpSource._end``), read back from the store.
        return await watch_controls.cleared_if_ended(self._running(), loop_id)


# ── the table ────────────────────────────────────────────────────────────


def bridge_of(svc: AutoNudgeService | None) -> EventBridge | None:
    bridges = getattr(svc, "_bridges", None) or ()
    return next((b for b in bridges if isinstance(b, EventBridge)), None)


async def bind(svc: AutoNudgeService | None, source: Any) -> EventBridge | None:
    """*svc* answers for *source*'s watch rows from now on, read once off the event loop.
    Called from both sides, whichever starts second: ``mcp_watch_turns.bind`` when the
    source starts, ``mcp_watch_turns.service_started`` when the service does. Called
    again, it keeps the one bridge and its one subscription and reads the rows again."""
    if svc is None or not isinstance(getattr(svc, "_bridges", None), list):
        return None  # No service, or one with no bridge table: nothing reads through it.
    from kiro_crew.events.api import SOURCE_WATCH

    bridge = bridge_of(svc)
    if bridge is None:
        bridge = EventBridge(svc)
        svc._bridges.append(bridge)
        svc.subscribe(bridge.own_loop_went)
    bridge.binding = source
    watch_view = getattr(source, "watch_view", None)
    if callable(watch_view):
        # Told before the read, so a write during it starts the read again.
        watch_view(bridge.told)
    try:
        rows = await asyncio.to_thread(source._events.rows_of_kind, SOURCE_WATCH)
    except Exception:  # noqa: BLE001 - unread stays "not known", never "none"
        logger.warning("AutoNudge: the watches on MCP events could not be read", exc_info=True)
        return bridge
    if bridge.binding is source:  # Not closed, nor replaced, while it was read.
        bridge.seed(rows)
    return bridge


def unbind(svc: AutoNudgeService | None) -> None:
    """The source closed (``mcp_watch_turns.unbind``)."""
    bridge = bridge_of(svc)
    if bridge is not None:
        bridge.unbound()


def unread(svc: Any) -> bool:
    """Whether *svc* keeps watches on MCP events and has not read them: a source is still
    being read, or none is bound now. What a person stopped is then not known either."""
    if not _events_on() or not isinstance(getattr(svc, "_bridges", None), list):
        return False
    bridge = bridge_of(svc)
    return bridge is None or not bridge.known


def is_watch(svc: Any, loop_id: str) -> bool:
    """Whether *loop_id* is a watch on MCP events *svc* answers for."""
    bridge = bridge_of(svc)
    return bridge is not None and bridge.by_id(loop_id) is not None


#: The refusal of an edit that drops a switch watch's pull request: this prefix, the url,
#: then :data:`LINK_KEPT_FIX`. The popover answers it coded (``watch_link_kept``) and words it
#: with its own field and button; a tool caller reads these words.
LINK_KEPT_PREFIX = "Your edit was not saved: this goal follows "
LINK_KEPT_FIX = "Put that link back in the message or the judge brief, then save."


def slot_or_watch(svc: Any, slot_key: str) -> NudgeLoop | None:
    """``get_by_slot`` for the readers a watch on MCP events answers in (the popover, the
    monitor tools, the heartbeat skip): the loop holding *slot_key*'s place, else the
    chat's watch. Every other reader asks ``get_by_slot`` alone, which leaves the watch
    out, as before it could be seen (it holds no place)."""
    if bridge_of(svc) is None:
        found: NudgeLoop | None = svc.get_by_slot(slot_key)
        return found
    return cast("NudgeLoop | None", svc.get_by_slot(slot_key, events=True))


def switch_watch(svc: Any, slot_key: str) -> NudgeLoop | None:
    """The live watch, running or paused, in *slot_key*'s chat armed under
    ``channel_servers.watches_on_events``,
    else None: the one an old-engine arm there is refused by or replaces
    (``schedule_bridge.arm_holder``). An opt-in ``deliver: "events"`` watch is not one."""
    from kiro_crew.dashboard.watches_on_events import under_switch

    bridge = bridge_of(svc)
    if bridge is None:
        return None
    for row in bridge._rows.values():
        view = view_of(row)
        # Paused is not ended: it holds the chat until a person replaces or removes it.
        if view is not None and view.slot_key == slot_key and not _row_ended(row):
            if under_switch(row.get("state")):
                return view
    return None


def person_stopped(svc: Any, slot_key: str) -> NudgeLoop | None:
    """The last watch in *slot_key*'s chat a person stopped, kept until its owner clears
    it, whatever other loop or watch is there; else None."""
    from kiro_crew.monitoring.models import MONITOR_STOP_USER, MonitorOutcome

    bridge = bridge_of(svc)
    stopped: list[NudgeLoop] = [
        view
        for view in (bridge.views() if bridge is not None else [])
        if view.slot_key == slot_key
        and view.monitor is not None
        and view.monitor.outcome is MonitorOutcome.USER_STOP
        and view.monitor.stopped_reason == MONITOR_STOP_USER
    ]
    return max(stopped, key=lambda view: view.created_ts) if stopped else None


def with_watches(svc: Any) -> list[NudgeLoop]:
    """``list_all`` and the watches on MCP events, for the popover's lists and the
    Automations page."""
    if bridge_of(svc) is None:
        return list(svc.list_all())
    return list(svc.list_all(events=True))


def loading_note(svc: AutoNudgeService | None) -> str:
    """With MCP event subscriptions on and the watches not read: :data:`LOADING_NOTE` while
    a source is bound and its rows are being read, which ends; :data:`NOT_RUNNING_NOTE`
    when none is bound, which may not. Else "" (off: no watch on MCP events runs, so
    none is missed)."""
    if not _events_on():
        return ""
    bridge = bridge_of(svc)
    if bridge is not None and bridge.known:
        return ""
    bound = bridge.binding is not None if bridge is not None else _source() is not None
    return LOADING_NOTE if bound else NOT_RUNNING_NOTE


def other_line(svc: AutoNudgeService | None, slot_key: str, acted_on: str = "") -> str:
    """The line an answer about the chat's own loop adds when the chat also holds a
    running watch on MCP events, else "": the watch is still there, and how to stop it."""
    bridge = bridge_of(svc)
    if bridge is None:
        return ""
    view = bridge.by_slot(slot_key)
    if view is None or not view.active or view.id == acted_on:
        return ""
    return (
        f"This chat also has a watch on MCP events {view.id} on {bridge.target(view.id)}. "
        f'It is still running; cancel(id: "{view.id}") ends it.'
    )


def other_summary(svc: AutoNudgeService | None, slot_key: str) -> dict[str, Any] | None:
    """``monitor_inspect``'s note of the chat's watch on MCP events when the chat's own
    loop is the one it reads, else None."""
    bridge = bridge_of(svc)
    if bridge is None or svc is None or svc.get_by_slot(slot_key) is None:
        return None
    view = bridge.by_slot(slot_key)
    if view is None:
        return None
    return {
        "id": view.id,
        "target": bridge.target(view.id),
        "watch": "gated" if view.gate else "typed",
        "active": view.active,
    }


# ── the structured monitor's verbs, routed (``monitor_records``, ``mutations``) ──

#: The budgets a watch on MCP events takes in an edit (``events.watch_controls``).
_BUDGET_FIELDS = ("max_runtime_secs", "max_agent_turns", "max_tokens", "max_provider_errors")


def _routed(svc: AutoNudgeService, monitor_id: str) -> EventBridge | None:
    from kiro_crew.autonudge_service import schedule_bridge

    if bridge_of(svc) is None:
        return None  # No watch on MCP events here: the writer runs as it always did.
    bridge = schedule_bridge.by_id(svc, monitor_id)
    return bridge if isinstance(bridge, EventBridge) else None


def routed(verb: str) -> Callable[[F], F]:
    """Send the structured monitor's *verb* (``stop``, ``update``, ``clear``) for a watch on
    MCP events to its bridge, behind the service's own write guards; every other id runs
    the decorated writer unchanged."""

    def wrap(writer: F) -> F:
        @functools.wraps(writer)
        async def routed_writer(svc: Any, monitor_id: str, *args: Any, **kwargs: Any) -> Any:
            bridge = _routed(svc, monitor_id)
            if bridge is None:
                return await writer(svc, monitor_id, *args, **kwargs)
            from kiro_crew.autonudge_service import schedule_bridge

            schedule_bridge.admit(svc)
            work = _VERBS[verb](bridge, monitor_id, **kwargs)
            return await schedule_bridge.drained(svc, work)

        return cast(F, routed_writer)

    return wrap


async def _stop(bridge: EventBridge, monitor_id: str, **kwargs: Any) -> NudgeLoop | None:
    return await bridge.stop_monitor(
        monitor_id,
        by_agent=bool(kwargs.get("by_agent")),
        reason=str(kwargs.get("user_reason") or ""),
    )


async def _update(bridge: EventBridge, monitor_id: str, **kwargs: Any) -> NudgeLoop | None:
    """``update_monitor`` for a watch on MCP events, with its refusals."""
    from kiro_crew.autonudge_service.model import NudgeAdmissionReason, NudgeAdmissionRefused
    from kiro_crew.autonudge_service.monitor_records import _MONITOR_UPDATE_POST_COMMIT

    check = kwargs.get("admission_check")
    if check is not None and not check():
        raise NudgeAdmissionRefused(
            "session changed before monitor update committed",
            reason=NudgeAdmissionReason.SESSION_CHANGED,
        )
    if any(kwargs.get(name) is not None for name in ("target", "objective", "also_wake_on")):
        raise ValueError(
            "a watch on MCP events keeps its pull request and objective: "
            "stop it and arm a new one to change them"
        )
    patch = dict(kwargs.get("budget_patch") or {})
    budgets = kwargs.get("budgets")
    if budgets is not None:
        patch = {name: getattr(budgets, name) for name in _BUDGET_FIELDS}
    edited = await bridge.update_monitor(
        monitor_id,
        cadence_secs=kwargs.get("cadence_secs"),
        wake_instructions=kwargs.get("wake_instructions"),
        budget_patch=patch or None,
    )
    post_commit = _MONITOR_UPDATE_POST_COMMIT.get()
    if post_commit is not None and edited is not None:
        # No credential to grant or revoke: ``kirocrew-watch`` reads GitHub with the
        # owner's own sign-in, whoever armed the watch.
        post_commit.ran = True
    return edited


async def _clear(bridge: EventBridge, monitor_id: str, **_kwargs: Any) -> bool:
    return await bridge.clear(monitor_id)


_VERBS: Mapping[str, Callable[..., Awaitable[Any]]] = MappingProxyType(
    {"stop": _stop, "update": _update, "clear": _clear}
)


#: :func:`restart`'s answer for a watch armed under ``channel_servers.watches_on_events``
#: while this gateway does not route to the Event service: today's engine arms it again.
TO_TODAYS_ENGINE = ("todays-engine", "", 0)


async def restart(
    svc: AutoNudgeService | None, state: Any, loop_id: str, monitor: Any
) -> tuple[NudgeLoop | None, str, int] | None:
    """The popover's Restart of a stopped typed watch on MCP events: armed again on its
    own row as it was armed, through the arm every such watch takes, then its edited
    interval put back. ``(view, error, status)``, or None when *loop_id* is not one. A
    watch armed under the switch, while this gateway does not route there (the switch
    off, or a start fact false), answers :data:`TO_TODAYS_ENGINE`: the route arms it on
    today's engine, then removes this row (:func:`removed_after_restart`)."""
    from kiro_crew.dashboard import session_directive_apply as directives
    from kiro_crew.dashboard import watches_on_events

    bridge = bridge_of(svc)
    if bridge is None or bridge.by_id(loop_id) is None:
        return None
    switch_keys = bridge.switch_keys(loop_id)
    if switch_keys.get(watches_on_events.UNDER_SWITCH) and not watches_on_events.routes():
        return TO_TODAYS_ENGINE  # type: ignore[return-value]
    interval = bridge.armed_interval(loop_id)
    try:
        await directives.restart_events_watch(
            state, bridge.made_by(loop_id), monitor, loop_id, interval, switch_keys
        )
    except directives._DirectiveDenied as exc:
        return None, str(exc), 409
    restarted = await bridge.refresh(loop_id)
    if restarted is not None and interval and monitor.cadence_secs != interval:
        if restarted.active:
            restarted = await bridge.update_monitor(loop_id, cadence_secs=monitor.cadence_secs)
        else:
            # Its first reading ended it: the ended watch keeps the edited interval.
            restarted = await bridge.ended_cadence(loop_id, monitor.cadence_secs)
    if restarted is None:
        return None, "structured monitor not found", 404
    return restarted, "", 200


async def removed_after_restart(svc: AutoNudgeService | None, loop_id: str) -> None:
    """The stopped watch *loop_id* was armed again on today's engine: its row goes."""
    bridge = bridge_of(svc)
    if bridge is not None:
        await bridge.clear(loop_id)
