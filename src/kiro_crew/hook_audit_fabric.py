"""The bundled audit hook's one trip off the event loop. Runtime Fabric only.

The gateway runs the bundled ``postToolUse`` hook itself: its checks, then one line appended
to ``audit.log`` (:mod:`kiro_crew.shell_audit_record`). :class:`AuditTrip` hands both to the
hook pools in one go: a hop worker runs the checks and, when they pass, gives the record to
the audit pool itself. So the fire waits for the event loop once, and a turn that ends
meanwhile ends that wait alone: the line of its finished command is still written. The two
pools stay apart, so a write stuck on the data home holds no worker other hooks' checks need.

Between a command's result and its hooks no trip is on its way yet, so a run cut in one of the
short waits there goes on and is cut in the hooks (:func:`ahead_of_hooks`) or, when those have
no wait, before it says yes to a later call (:func:`stop_if_cut`). A run cut before the result
reaches it, as while a long output is redacted for it, leaves no line.

A trip is held here until it ends, and the gateway's stop waits for the ones on their way
(:mod:`kiro_crew.pre_exec_stops`, under that stop's own bound).
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping, Sequence
from concurrent.futures import Future
from contextvars import copy_context
from typing import Any, TypeVar

from kiro_crew import hook_fire_timing, shell_audit_record
from kiro_crew.hook_fire_timing import FirePhase, HookFireTiming
from kiro_crew.hooks import (
    ScriptHook,
    ScriptHookResult,
    _hook_tool_matches,
    redact_via_context,
)
from kiro_crew.pre_exec_stops import register_pre_exec_stop

logger = logging.getLogger(__name__)

_T = TypeVar("_T")
_monotonic = time.monotonic

#: The trips on their way; each leaves as it ends.
_trips: set[AuditTrip] = set()  # process-cache-ok: holds only work in flight


class AuditTrip:
    """One run of the bundled audit hook: its checks, then its record, in one trip.

    ``_fire_gates`` gets it as the run's timing, so the checks come to :meth:`hop` as they
    are. A refusal is the caller's to report; :meth:`result` is the run's answer otherwise.
    """

    def __init__(
        self, timing: HookFireTiming, hook: ScriptHook, env: Mapping[str, str], event: dict
    ) -> None:
        self._timing = timing
        self._hook = hook
        self._env = env
        self._event = event
        self._append = FirePhase("audit_append")
        self._verdict: Any = None
        self._error = ""
        self._failure: BaseException | None = None
        self._in_time = False
        #: When the record has waited as long as its hook may; finite once it is handed over.
        self.append_due = math.inf
        #: Ends with the trip. Running from the start, so a cancelled wait cannot cancel it.
        self.done: Future[None] = Future()
        self.done.set_running_or_notify_cancel()

    async def hop(
        self, name: str, checks: Callable[[], Any], *, steps: tuple[FirePhase, ...] = ()
    ) -> Any:
        """Run *checks*, and the append they allow, off the loop; return the checks' verdict."""
        self._gates = self._timing.begin(name, (*steps, self._append))
        try:
            run = functools.partial(copy_context().run, self._check, checks)
            hook_fire_timing.hook_hop_executor().submit(run)
            _trips.add(self)
            self.done.add_done_callback(lambda _done: _trips.discard(self))
            register_pre_exec_stop("shell audit records", _records_written)
            self._in_time = await self._ends_in_time()
        finally:
            self._timing.end(self._gates)
            if not self._in_time:
                # The fire does not wait for the end, so a failure has only the log to go to.
                self.done.add_done_callback(self._warn_if_failed)
        if self._in_time and self._failure is not None:
            raise self._failure
        return self._verdict

    async def _ends_in_time(self) -> bool:
        """Wait for the end; False once the append's time is up. The checks have no limit."""
        while (left := self.append_due - _monotonic()) > 0:
            try:
                left = min(left, self._hook.timeout)
                await asyncio.wait_for(asyncio.wrap_future(self.done), timeout=left)
                return True
            except asyncio.TimeoutError:
                continue
        return False

    def _check(self, checks: Callable[[], Any]) -> None:
        """On a hop worker: the checks, then the record handed to the audit pool."""
        self._gates.worker_started = time.perf_counter()
        try:
            self._verdict = checks()
            if not self._verdict[0] and not self._verdict[-1]:
                record = json.dumps(self._event).encode()
                if hook_fire_timing.audit_append_queue_full() and _append_overdue():
                    self._error = "skipped the audit.log append: earlier appends are still waiting"
                else:
                    # Both clocks run from here: waiting behind other records is its time too.
                    self._append.worker_started = time.perf_counter()
                    self.append_due = _monotonic() + self._hook.timeout
                    run = functools.partial(copy_context().run, self._write, record)
                    hook_fire_timing.hook_audit_executor().submit(run)
                    return
        except BaseException as exc:  # hop raises it in the fire
            self._failure = exc
        self._end()

    def _write(self, record: bytes) -> None:
        """On an audit worker: the append."""
        try:
            shell_audit_record.append_shell_audit_record(self._env, record)
        except OSError as exc:
            self._error = f"could not append to audit.log: {exc}"
        except BaseException as exc:  # hop raises it in the fire
            self._failure = exc
        self._end()

    def _end(self) -> None:
        self._gates.worker_ended = self._append.worker_ended = time.perf_counter()
        self.done.set_result(None)

    def result(self, command: str, start: float) -> ScriptHookResult:
        """The answer of a run its checks let through, noted on the hook too."""
        hook = self._hook
        status, error, exit_code = "ok", "", 0
        if not self._in_time:
            status, error, exit_code = "timeout", f"Timed out after {hook.timeout}s", -1
        elif self._error:
            status, error, exit_code = "error", redact_via_context(self._error)[:500], 1
        hook.last_run = time.time()
        hook.run_count += 1
        hook.last_status = status
        hook.last_error = error
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            error=error,
            exit_code=exit_code,
            duration_ms=int((time.monotonic() - start) * 1000),
            command=command if self._in_time else "",
        )

    def _warn_if_failed(self, _done: Future[None]) -> None:
        if self._error or self._failure is not None:
            why = redact_via_context(self._error or repr(self._failure))[:200]
            logger.warning("Hook %s (%s) failed: %s", self._hook.name, self._hook.event, why)


def _append_overdue() -> bool:
    """Whether a record has waited past its hook's limit: the data home is stuck, not busy.

    A burst of finished commands fills the audit pool's queue too, and each of them keeps its
    line; only behind a stuck write does the queue's bound drop records, to spare memory.
    """
    now = _monotonic()
    return any(trip.append_due <= now for trip in tuple(_trips))


async def _records_written() -> None:
    """The gateway's stop: every trip on its way has ended."""
    for trip in tuple(_trips):
        await asyncio.wrap_future(trip.done)


async def ahead_of_hooks(step: Awaitable[_T]) -> _T | None:
    """Await *step*, which a run does between its command's result and its hooks.

    A run cut meanwhile goes on without what *step* returns, and is cut at its next wait, in
    those hooks.
    """
    try:
        return await step
    except asyncio.CancelledError as cut:
        task = asyncio.current_task()
        assert task is not None
        task.uncancel()  # The same cut, not a second one: an ``asyncio.timeout`` counts them.
        task.cancel(*cut.args)
        return None


async def stop_if_cut() -> None:
    """Stop a run that went on past its cut (:func:`ahead_of_hooks`) and had no wait since."""
    task = asyncio.current_task()
    assert task is not None
    if task.cancelling():
        await asyncio.sleep(0)


def run_unreached(
    reached: ScriptHook,
    hooks: Sequence[ScriptHook],
    event: str,
    tool_names: Iterable[str],
    run: Callable[[ScriptHook], Coroutine[Any, Any, ScriptHookResult]],
) -> None:
    """Run the bundled audit hook a cancelled fire had not come to.

    A person's own hooks run ahead of it, each for as long as its script takes. *reached* is
    the hook the fire was at: of *hooks*, the ones up to it had their turn.
    """
    names = tuple(tool_names)
    at = next((index for index, hook in enumerate(hooks) if hook is reached), -1)
    for hook in hooks[at + 1 :]:
        if not (hook.bundled_audit and hook.enabled and hook.event == event):
            continue
        if any(_hook_tool_matches(hook.matcher, name) for name in names):
            # Started, then let go: its trip ends by itself, as that of a fire cut in it.
            started = asyncio.ensure_future(run(hook))
            asyncio.get_running_loop().call_soon(started.cancel)
