"""The scheduler: polls each watch on time and wakes its target when there is news.

One task per gateway, and none while no watch is on: :func:`start_if_needed` looks once
after the gateway serves, and :meth:`WatchService.changed` starts it when the owner adds
or resumes a watch. Due times live in memory; a restart spreads the first polls out.

A watch's memory (:class:`.engine.WatchState`) is saved after its message was taken, never
before, so news is not lost when the target cannot take it. A busy chat queues the message
in memory only, so the state keeps each one under its queue entry's id until that entry
runs or is removed. What is left after a restart is sent again, also for a watch that
paused itself meanwhile.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from kiro_crew import webhooks
from kiro_crew.dashboard import inbox_settle
from kiro_crew.event_watch import engine
from kiro_crew.event_watch.executor import MAX_POLLS
from kiro_crew.event_watch.sources import PollResult, WatchError, WatchItem, watch_source
from kiro_crew.event_watch.store import PAUSED_BY_OWNER, WatchStore
from kiro_crew.webhook_connections import WATCH_CREATOR

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.dashboard.webhook_delivery import Delivery

logger = logging.getLogger(__name__)

#: After the gateway serves, so a watch adds nothing to what startup does.
START_DELAY_SECONDS = 15.0
#: The first polls after a start fall within this many seconds of it.
START_SPREAD_SECONDS = 30.0
POLL_TIMEOUT_SECONDS = 150.0
#: How long to wait before reading a store that could not be read again.
STORE_RETRY_SECONDS = 60.0
#: How often the queues are looked at for messages that ran or were removed. A gateway
#: killed within it repeats such a message after the restart.
SETTLE_SECONDS = 5.0


class _Limit(WatchItem):
    """The item that says a list was too long to check whole; a source's own ID may be
    the same text."""


@dataclass(frozen=True)
class Preview:
    """What a poll would find now: every item, and which would wake the agent."""

    items: tuple[WatchItem, ...]
    fresh: tuple[WatchItem, ...]
    #: False when the watch has not recorded what exists yet, so nothing wakes it.
    baseline: bool
    #: Says that the list is longer than what is checked; not one of *items*.
    limit: WatchItem | None = None
    #: The first poll cannot record all there is.
    partial: bool = False


async def switch_on() -> bool:
    """Whether the owner's switch and the policy let anything be polled."""
    return await asyncio.to_thread(webhooks.token_store().is_switch_on)


async def require_switch() -> None:
    """Refuse a check the owner asks for while nothing may be polled."""
    if not await switch_on():
        raise WatchError("webhooks_off", "Webhooks are turned off, so nothing is checked")


async def _poll(source_kind: str, params: dict[str, str], saved: engine.WatchState) -> PollResult:
    """One poll of a source; whatever goes wrong comes out as :class:`WatchError`.

    Of a list that is too long the first items are used, and one more item says so.
    """
    source = watch_source(source_kind)
    if source is None:
        raise WatchError("invalid", f"this version of Kiro Crew has no {source_kind} source")
    try:
        result = await asyncio.wait_for(source.poll(params, saved.cursor), POLL_TIMEOUT_SECONDS)
    except WatchError:
        raise
    except asyncio.TimeoutError:
        raise WatchError("unavailable", "it took too long to answer") from None
    except Exception as exc:
        logger.warning("event watch: a %s poll failed", source_kind, exc_info=True)
        raise WatchError("unavailable", f"the check failed ({type(exc).__name__})") from exc
    if len(result.items) <= engine.ITEMS_MAX:
        return result
    kept = result.items[: engine.ITEMS_MAX - 1]
    title = f"The list is too long: only its first {len(kept)} items are checked. Narrow the watch"
    return replace(result, items=(_Limit("more:items", "limit", title), *kept))


class WatchService:
    def __init__(self, state: DashboardState, store: WatchStore | None = None) -> None:
        self.state = state
        self.store = store or WatchStore()
        #: When each watch's last check was done and saved, whatever came of it.
        self.checked: dict[str, float] = {}
        #: The queue entries this process made, each with its watch, until they are seen gone.
        self._queued: dict[str, str] = {}
        self._settling: asyncio.Task[None] | None = None
        self._due: dict[str, float] = {}
        self._running: dict[str, asyncio.Task[None]] = {}
        self._task: asyncio.Task[None] | None = None
        self._changed = asyncio.Event()
        #: Shared by the scheduler and a test the owner asks for.
        self._slots = asyncio.Semaphore(MAX_POLLS)

    # -- the loop --

    def start(self, delay: float = 0.0) -> None:
        if self._task is None or self._task.done():
            self._task = self._spawn(self._run(delay), "event-watches")

    def changed(self, watch_id: str = "") -> None:
        """The owner changed the watches; *watch_id* is polled now."""
        if watch_id:
            self._due[watch_id] = 0.0
            inbox_settle.settle_paused_watch(self.state, watch_id)
        self._changed.set()
        self.start()

    def _spawn(self, work: Any, name: str) -> asyncio.Task[None]:
        task: asyncio.Task[None] = asyncio.create_task(work, name=name)
        # Held here so a running task is not collected; it ends with the gateway's loop.
        self.state._background_tasks.add(task)
        task.add_done_callback(self.state._background_tasks.discard)
        return task

    async def _run(self, delay: float) -> None:
        if delay:
            await asyncio.sleep(delay)
            from kiro_crew.dashboard.server import await_crewmate_prune_settled

            await await_crewmate_prune_settled(self.state, before="event watches")
        starting = left = bool(delay)
        while True:
            self._changed.clear()
            try:
                if left:
                    await self._send_left()
                    left = False
                rows = await asyncio.to_thread(self._enabled)
            except (webhooks.WebhookStoreUnreadable, OSError):
                logger.warning("event watches: the store could not be read", exc_info=True)
                await self._wait(STORE_RETRY_SECONDS)
                continue
            if not rows and not self._changed.is_set():
                # changed() starts a new task; it runs on this loop, so it cannot fall
                # between the check above and the return.
                self._due.clear()
                self._task = None
                return
            await self._wait(self._start_due(rows, starting))
            starting = False

    def _enabled(self) -> list[dict[str, Any]]:
        return [row for row in self.store.watches() if row.get("enabled") is True]

    def _start_due(self, rows: list[dict[str, Any]], starting: bool) -> float | None:
        """Start the polls that are due; seconds to the next one, None when a poll's end
        decides it."""
        now = time.monotonic()
        live = {row["id"] for row in rows}
        self._due = {key: due for key, due in self._due.items() if key in live}
        for row in rows:
            spread = min(START_SPREAD_SECONDS, float(row["interval_seconds"])) if starting else 0.0
            self._due.setdefault(row["id"], now + random.uniform(0, spread))
        # The longest due first, so slow watches cannot keep another from its turn.
        for row in sorted(rows, key=lambda row: self._due[row["id"]]):
            busy = row["id"] in self._running or len(self._running) >= MAX_POLLS
            if self._due[row["id"]] <= now and not busy:
                task = self._spawn(self._turn(row), f"event-watch-{row['id']}")
                self._running[row["id"]] = task
        waiting = [due for key, due in self._due.items() if key not in self._running]
        if not waiting or len(self._running) >= MAX_POLLS:
            return None
        return max(0.0, min(waiting) - now)

    async def _wait(self, seconds: float | None) -> None:
        try:
            await asyncio.wait_for(self._changed.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    async def _turn(self, row: dict[str, Any]) -> None:
        delay = float(row["interval_seconds"])
        # A poll asked for while this one runs must not be overwritten below.
        self._due[row["id"]] = time.monotonic() + delay
        planned = self._due[row["id"]]
        try:
            delay = await self.check(row)
        except Exception:
            logger.warning("event watch %s: the check failed", row["id"], exc_info=True)
        finally:
            self._running.pop(row["id"], None)
            if self._due.get(row["id"]) == planned:
                self._due[row["id"]] = time.monotonic() + delay
            self._changed.set()

    # -- one watch --

    async def check(self, row: dict[str, Any]) -> float:
        """Poll *row* once and act on it. Seconds until it is due again."""
        watch_id, interval = row["id"], int(row["interval_seconds"])
        # Before the poll: turning webhooks or the watch off since then ends it.
        off_at = await asyncio.to_thread(webhooks.token_store().switched_off_at)
        if not await switch_on():
            return float(interval)
        loaded = await asyncio.to_thread(self.store.load_state, watch_id)
        failed: tuple[str, str] | None = None
        async with self._slots:
            # Read again: a command must not start once the owner stopped it.
            if await asyncio.to_thread(self._still_on, row, off_at) is None:
                return float(interval)
            try:
                result = await _poll(row["source"], row["params"], loaded)
            except WatchError as exc:
                failed = exc.code, str(exc)
        current = await asyncio.to_thread(self._still_on, row, off_at)
        if current is None:
            return float(interval)
        saved, fresh = self._carried(loaded, off_at), []
        if failed is None:
            if not saved.baseline:
                saved = replace(saved, partial=result.partial)
            fresh = engine.new_items(result.items, saved.seen) if saved.baseline else []
            seen = engine.remember(result.items, saved.seen)
            saved = replace(saved, baseline=True, cursor=result.cursor, seen=seen)
        news = await asyncio.to_thread(engine.news_rows, saved.pending, fresh)
        # What was found before is sent even when this poll failed.
        saved, refused = await self._send(current, saved, news)
        failed = failed or refused
        if failed is not None:
            return await self._failed(row, saved, *failed)
        after = replace(saved, failures=0, error_code="", error="")
        if sorted(after.seen) != sorted(loaded.seen) or replace(after, seen=loaded.seen) != loaded:
            after = replace(after, checked_at=time.time())
            if not await asyncio.to_thread(self.store.save_state, row, after):
                self._drop(watch_id)
                return float(interval)
        self.checked[watch_id] = time.time()
        return engine.retry_delay(interval, 0)

    def forget(self, watch_id: str) -> None:
        """The owner deleted the watch: drop what this process knows of it, its note too."""
        self._drop(watch_id)
        inbox_settle.settle_paused_watch(self.state, watch_id)

    def _drop(self, watch_id: str) -> None:
        """Drop what this process knows of a watch that was deleted or starts over."""
        self.checked.pop(watch_id, None)
        self._queued = {key: owner for key, owner in self._queued.items() if owner != watch_id}

    def _carried(self, saved: engine.WatchState, off_at: float) -> engine.WatchState:
        """*saved* without what must not be sent any more: all it held when webhooks were
        turned off since, else the messages whose queue entry ran or was removed."""
        if saved.off_at != off_at:
            return replace(saved, pending=[], pending_more=0, waiting=[], off_at=off_at)
        gone = self._gone()
        return replace(saved, waiting=[m for m in saved.waiting if m["entry"] not in gone])

    def _gone(self) -> set[str]:
        """The entries this process queued that no queue has any more."""
        from kiro_crew.dashboard.webhook_queue import all_waiting_ids

        return set(self._queued) - all_waiting_ids(self.state)

    async def _send(
        self, row: dict[str, Any], saved: engine.WatchState, news: list[dict[str, str]]
    ) -> tuple[engine.WatchState, tuple[str, str] | None]:
        """Send what an earlier gateway's queue still had, each message again as it was,
        then *news*. The state with what became of them, and why one was not taken."""
        source = watch_source(row["source"])
        label = source.label if source is not None else row["source"]
        waiting: list[dict[str, Any]] = []
        refused = ""
        for message in saved.waiting:
            if message["entry"] not in self._queued and not refused:
                delivery = await self._wake(row, message, saved.off_at)
                refused = delivery.refused
                if not refused:
                    saved = replace(saved, last_woke_at=time.time())
                    if not delivery.queue_id:
                        continue
                    message = {**message, "entry": delivery.queue_id}
            waiting.append(message)
        if news and not refused:
            message = {
                "text": engine.compose_message(label, news, saved.pending_more),
                "items": len(news) + saved.pending_more,
            }
            delivery = await self._wake(row, message, saved.off_at)
            refused = delivery.refused
            if not refused:
                news = []
                saved = replace(saved, pending_more=0, last_woke_at=time.time())
                if delivery.queue_id:
                    waiting.append({**message, "entry": delivery.queue_id})
        # What was found is kept, not found again: it may be gone by the next poll.
        held, more = engine.bounded(news, saved.pending_more)
        saved = replace(saved, waiting=waiting, pending=held, pending_more=more)
        return saved, _refusal(refused) if refused else None

    async def _send_left(self) -> None:
        """After a start: send what an earlier gateway's queues still had for the watches
        that paused themselves since. A watch that is on does so at its first check."""
        if not await switch_on():
            return
        off_at = await asyncio.to_thread(webhooks.token_store().switched_off_at)
        rows = await asyncio.to_thread(self.store.watches)
        for row in rows:
            if row.get("enabled") is True or row.get("paused_reason") == PAUSED_BY_OWNER:
                continue
            # So :meth:`_settle` leaves the file alone until what was sent is in it.
            self._running[row["id"]] = asyncio.current_task()  # type: ignore[assignment]
            try:
                saved = await asyncio.to_thread(self.store.load_state, row["id"])
                if saved.waiting and saved.off_at == off_at:
                    sent, _ = await self._send(row, saved, [])
                    await self._change(row, waiting=sent.waiting, last_woke_at=sent.last_woke_at)
            except Exception:
                logger.warning("event watch %s: its messages wait", row["id"], exc_info=True)
            finally:
                self._running.pop(row["id"], None)

    async def _change(self, row: dict[str, Any], **changes: Any) -> None:
        await asyncio.to_thread(
            self.store.change_state, row, lambda saved: replace(saved, **changes)
        )

    async def _settle(self) -> None:
        """Strike each queued message off its watch's file soon after it ran or was removed,
        so a restart does not send it again."""
        from kiro_crew.session import process_shutdown_requested

        while self._queued:
            await asyncio.sleep(SETTLE_SECONDS)
            if process_shutdown_requested(getattr(self.state, "sessions", None)):
                return  # its queues empty without a turn
            for watch_id in sorted({self._queued[entry] for entry in self._gone()}):
                if watch_id in self._running:
                    continue  # its check does this
                # No check may start on what this is about to change.
                self._running[watch_id] = asyncio.current_task()  # type: ignore[assignment]
                try:
                    await self._strike(watch_id)
                except (webhooks.WebhookStoreUnreadable, OSError):
                    logger.warning("event watch %s: not settled", watch_id, exc_info=True)
                finally:
                    self._running.pop(watch_id, None)
                    self._changed.set()

    async def _strike(self, watch_id: str) -> None:
        gone = self._gone()

        def struck(saved: engine.WatchState) -> engine.WatchState:
            return replace(saved, waiting=[m for m in saved.waiting if m["entry"] not in gone])

        row = await asyncio.to_thread(self.store.get, watch_id)
        if row is not None:
            await asyncio.to_thread(self.store.change_state, row, struck)
        for entry in [key for key in gone if self._queued.get(key) == watch_id]:
            del self._queued[entry]

    def _still_on(self, row: dict[str, Any], off_at: float) -> dict[str, Any] | None:
        """*row* as it is stored now, None when the owner stopped it while its poll ran.

        Turning the watch or webhooks off leaves a time stamp, so being on again by now
        does not hide it. *off_at* is that of webhooks as the poll began. Reads files: off
        the loop.
        """
        tokens = webhooks.token_store()
        if not tokens.is_switch_on() or tokens.switched_off_at() != off_at:
            return None
        current = self.store.get(row["id"])
        if current is None or current.get("enabled") is not True:
            return None
        return current if current.get("cut_at") == row.get("cut_at") else None

    async def _wake(self, row: dict[str, Any], message: dict[str, Any], off_at: float) -> Delivery:
        """Send one *message*, a row of ``WatchState.waiting``."""
        from kiro_crew.dashboard import webhook_delivery

        delivery = await webhook_delivery.deliver_message(
            self.state,
            row["target"],
            label=row["label"],
            text=message["text"],
            instruction=str(row.get("instruction") or ""),
            connection=row["id"],
            cut_mark=webhooks.cut_mark(off_at, row.get("cut_at")),
            created_by=WATCH_CREATOR,
        )
        _audit(
            "watches.wake",
            "denied" if delivery.refused else "success",
            f"watch:{row['id']}:items={message['items']}",
            delivery.refused,
        )
        if delivery.queue_id:
            self._queued[delivery.queue_id] = row["id"]
            if self._settling is None or self._settling.done():
                self._settling = self._spawn(self._settle(), "event-watch-settle")
        return delivery

    async def _failed(
        self, row: dict[str, Any], saved: engine.WatchState, code: str, why: str
    ) -> float:
        from kiro_crew.security import redact

        # Counted per code: a rate limit in between does not add up to a lost sign-in.
        failures = saved.failures + 1 if saved.error_code == code else 1
        why = redact(why)[: engine.TEXT_MAX]
        after = replace(
            saved, failures=failures, error_code=code, error=why, checked_at=time.time()
        )
        if not await asyncio.to_thread(self.store.save_state, row, after):
            self._drop(row["id"])
            return float(row["interval_seconds"])
        self.checked[row["id"]] = time.time()
        if engine.should_pause(code, failures) and await asyncio.to_thread(
            self.store.pause_failed, row, code
        ):
            _audit("watches.pause", "success", f"watch:{row['id']}", code)
            self._ring(row, why)
        return engine.retry_delay(int(row["interval_seconds"]), failures)

    def _ring(self, row: dict[str, Any], why: str) -> None:
        """Say in the bell that a watch stopped: nobody looks at it while it is quiet."""
        from kiro_crew.notifications.bus import NotificationPayload

        try:
            self.state.notification_bus.push(
                NotificationPayload(
                    source="system",
                    channel="system.agent",
                    priority="default",
                    title=f"Watch paused: {row['label']}",
                    body=f"{why}\n\nResume it in Settings > Webhooks.",
                    key=f"event-watch:{row['id']}",
                    record={inbox_settle.PAUSED_WATCH_FIELD: {"id": row["id"]}},
                    waits_on_person=True,  # it stays off until they turn it on again
                )
            )
        except Exception:
            logger.warning("event watch %s: the pause note failed", row["id"], exc_info=True)

    async def resume(self, row: dict[str, Any]) -> None:
        """Forget what stood in the way of *row*, which the owner is turning on again.

        After a pause of the owner's own, what happened meanwhile is not news: the next
        poll only records it. After a failure it is: nobody chose to miss it.
        """
        watch_id = row["id"]
        if row.get("paused_reason") == PAUSED_BY_OWNER:
            await asyncio.to_thread(self.store.forget, watch_id)
            self._drop(watch_id)
            return
        await self._change(row, failures=0, error_code="", error="")

    async def preview(self, source: str, params: dict[str, str], watch_id: str = "") -> Preview:
        """What a poll finds now. Wakes nobody and saves nothing."""
        saved = engine.WatchState()
        if watch_id:
            saved = await asyncio.to_thread(self.store.load_state, watch_id)
        async with self._slots:
            await require_switch()
            if watch_id and await asyncio.to_thread(self.store.get, watch_id) is None:
                raise WatchError("not_found", "the watch was deleted")
            result = await _poll(source, params, saved)
        items = tuple(item for item in result.items if not isinstance(item, _Limit))
        limit = next((item for item in result.items if isinstance(item, _Limit)), None)
        fresh = engine.new_items(items, saved.seen) if saved.baseline else []
        partial = saved.partial if saved.baseline else result.partial
        return Preview(items, tuple(fresh), saved.baseline, limit, partial)


def _refusal(refused: str) -> tuple[str, str]:
    """Why a target did not take a message, as the watch's own code and reason."""
    from kiro_crew.dashboard import webhook_delivery as told

    if refused in (told.QUEUE_FULL, told.CHAT_LIMIT, told.NOT_NOW):
        return "unavailable", told.REASONS[refused]
    return "target_unavailable", "the chat, Bot or agent this watch wakes is closed or gone"


def _audit(operation: str, outcome: str, resources: str, error: str = "") -> None:
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller="event-watch",
        operation=operation,
        outcome=outcome,
        source="event-watch",
        resources=resources,
        error=error,
    )


_service: WatchService | None = None  # process-cache-ok: rebuilt for another dashboard state


def service(state: DashboardState) -> WatchService:
    """The gateway's one scheduler; making it starts nothing."""
    global _service
    if _service is None or _service.state is not state:
        _service = WatchService(state)
    return _service


def start_if_needed(state: DashboardState) -> None:
    """After the gateway serves: look for watches a little later, in a task of its own."""
    service(state).start(START_DELAY_SECONDS)
