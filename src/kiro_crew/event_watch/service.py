"""The scheduler: polls each watch on time and wakes its target when there is news.

One task per gateway, and none while no watch is on: :func:`start_if_needed` looks once
after the gateway serves, and :meth:`WatchService.changed` starts it when the owner adds
or resumes a watch. Due times live in memory; a restart spreads the first polls out.

A watch's memory (:class:`.engine.WatchState`) is saved after its message was taken, never
before, so news is not lost when the target cannot take it. A busy chat queues the message
in memory only, so the state keeps it until a later check finds the queue has let it go. A
gateway that stops before that says it once more after the restart.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from kiro_crew import webhooks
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


async def switch_on() -> bool:
    """Whether the owner's switch and the policy let anything be polled."""
    return await asyncio.to_thread(webhooks.token_store().is_switch_on)


async def require_switch() -> None:
    """Refuse a check the owner asks for while nothing may be polled."""
    if not await switch_on():
        raise WatchError("auth", "Webhooks are turned off, so nothing is checked")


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
        #: The watches whose queued news this process put in a queue.
        self._queued_here: set[str] = set()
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
        starting = bool(delay)
        while True:
            self._changed.clear()
            try:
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
        admitted_at = time.time()
        if not await switch_on():
            return float(interval)
        loaded = await asyncio.to_thread(self.store.load_state, watch_id)
        failed: tuple[str, str] | None = None
        async with self._slots:
            # Read again: a command must not start once the owner stopped it.
            if await asyncio.to_thread(self._still_on, row, admitted_at) is None:
                return float(interval)
            try:
                result = await _poll(row["source"], row["params"], loaded)
            except WatchError as exc:
                failed = exc.code, str(exc)
        current = await asyncio.to_thread(self._still_on, row, admitted_at)
        if current is None:
            return float(interval)
        off_at = await asyncio.to_thread(webhooks.token_store().switched_off_at)
        saved, fresh = self._carried(watch_id, loaded, off_at), []
        if failed is None:
            fresh = engine.new_items(result.items, saved.seen) if saved.baseline else []
            seen = engine.remember(result.items, saved.seen)
            saved = replace(saved, baseline=True, cursor=result.cursor, seen=seen)
        news = await asyncio.to_thread(engine.news_rows, saved.pending, fresh)
        if news:
            # What was found before is sent even when this poll failed.
            saved, refused = await self._send(current, saved, news, admitted_at)
            failed = failed or refused
        if failed is not None:
            return await self._failed(row, saved, *failed)
        after = replace(saved, failures=0, error_code="", error="")
        if sorted(after.seen) != sorted(loaded.seen) or replace(after, seen=loaded.seen) != loaded:
            if not await asyncio.to_thread(self.store.save_state, row, after):
                self.forget(watch_id)
                return float(interval)
        self.checked[watch_id] = time.time()
        return engine.retry_delay(interval, 0)

    def forget(self, watch_id: str) -> None:
        """Drop what this process knows of a watch that was deleted or starts over."""
        self.checked.pop(watch_id, None)
        self._queued_here.discard(watch_id)

    def _carried(self, watch_id: str, saved: engine.WatchState, off_at: float) -> engine.WatchState:
        """*saved* with the news it still has to send in ``pending``.

        News from before webhooks were last turned off goes. News in a queue stays there
        while the queue has it; a queue of an earlier gateway is gone, so its news is sent
        again.
        """
        from kiro_crew.dashboard.webhook_queue import is_waiting

        if saved.pending and saved.pending_at <= off_at:
            saved = replace(saved, pending=[], pending_more=0, pending_at=0.0)
        if not saved.queued or (
            saved.queued_at > off_at
            and watch_id in self._queued_here
            and is_waiting(self.state, watch_id)
        ):
            return saved
        if saved.queued_at > off_at and watch_id not in self._queued_here:
            rows = engine.merge_rows(saved.queued, saved.pending)
            rows, more = engine.bounded(rows, saved.queued_more + saved.pending_more)
            at = max(saved.queued_at, saved.pending_at)
            saved = replace(saved, pending=rows, pending_more=more, pending_at=at)
        self._queued_here.discard(watch_id)
        return replace(saved, queued=[], queued_more=0, queued_at=0.0)

    async def _send(
        self,
        row: dict[str, Any],
        saved: engine.WatchState,
        news: list[dict[str, str]],
        admitted_at: float,
    ) -> tuple[engine.WatchState, tuple[str, str] | None]:
        """Send *news*; the state with what became of it, and why it was not taken."""
        from kiro_crew.dashboard import webhook_delivery

        delivery = await self._wake(row, news, admitted_at, saved.pending_more)
        if delivery.refused:
            # What was found is kept, not found again: it may be gone by the next poll.
            held, more = engine.bounded(news, saved.pending_more)
            kept = replace(saved, pending=held, pending_more=more, pending_at=admitted_at)
            return kept, _refusal(delivery.refused)
        sent = replace(saved, pending=[], pending_more=0, pending_at=0.0, last_woke_at=time.time())
        if delivery.status == webhook_delivery.QUEUED:
            self._queued_here.add(row["id"])
            rows = engine.merge_rows(saved.queued, news)
            rows, more = engine.bounded(rows, saved.queued_more + saved.pending_more)
            sent = replace(sent, queued=rows, queued_more=more, queued_at=admitted_at)
        return sent, None

    def _still_on(self, row: dict[str, Any], since: float) -> dict[str, Any] | None:
        """*row* as it is stored now, None when the owner stopped it while its poll ran.

        Turning the watch or webhooks off leaves a time stamp, so being on again by now
        does not hide it. Reads files: off the loop.
        """
        tokens = webhooks.token_store()
        if not tokens.is_switch_on() or tokens.switched_off_at() >= since:
            return None
        current = self.store.get(row["id"])
        if current is None or current.get("enabled") is not True:
            return None
        return current if current.get("cut_at") == row.get("cut_at") else None

    async def _wake(
        self, row: dict[str, Any], news: list[dict[str, str]], admitted_at: float, more: int = 0
    ) -> Delivery:
        """Send the one message for *news*."""
        from kiro_crew.dashboard import webhook_delivery

        source = watch_source(row["source"])
        label = source.label if source is not None else row["source"]
        delivery = await webhook_delivery.deliver_message(
            self.state,
            row["target"],
            label=row["label"],
            text=engine.compose_message(label, news, more),
            instruction=str(row.get("instruction") or ""),
            connection=row["id"],
            admitted_at=admitted_at,
            created_by=WATCH_CREATOR,
        )
        _audit(
            "watches.wake",
            "denied" if delivery.refused else "success",
            f"watch:{row['id']}:items={len(news) + more}",
            delivery.refused,
        )
        return delivery

    async def _failed(
        self, row: dict[str, Any], saved: engine.WatchState, code: str, why: str
    ) -> float:
        from kiro_crew.security import redact

        # Counted per code: a rate limit in between does not add up to a lost sign-in.
        failures = saved.failures + 1 if saved.error_code == code else 1
        why = redact(why)[: engine.TEXT_MAX]
        after = replace(saved, failures=failures, error_code=code, error=why)
        if not await asyncio.to_thread(self.store.save_state, row, after):
            self.forget(row["id"])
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
            self.forget(watch_id)
            return
        saved = await asyncio.to_thread(self.store.load_state, watch_id)
        cleared = replace(saved, failures=0, error_code="", error="")
        await asyncio.to_thread(self.store.save_state, row, cleared)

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
        return Preview(items, tuple(fresh), saved.baseline, limit)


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
