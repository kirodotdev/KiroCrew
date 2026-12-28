"""A thread's answer waits its turn behind the calls the thread queued on the loop.

``_EndsFirst`` makes every thread end before the loop starts to watch it, the case in
which CPython 3.13.12 and 3.14.3 set the answer on the spot. ``newer`` stands in for
such an interpreter, so the order is checked on each Python the suite runs on.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from collections.abc import Callable
from typing import Any

import pytest

from kiro_crew.platform_compat_offloop_spawn import gateway_loop_factory


class _EndsFirst(concurrent.futures.Executor):
    """A pool whose thread has always ended when ``submit`` returns."""

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        answer: concurrent.futures.Future[Any] = concurrent.futures.Future()

        def work() -> None:
            try:
                answer.set_result(fn(*args, **kwargs))
            except Exception as error:
                answer.set_exception(error)

        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        return answer


def _answered_on_the_spot(
    self: asyncio.AbstractEventLoop, executor: Any, func: Callable[..., Any], *args: Any
) -> asyncio.Future[Any]:
    """The stock method's answer on a newer interpreter, for a thread that ended first."""
    ended = executor.submit(func, *args)
    answer = self.create_future()
    if ended.exception() is not None:
        answer.set_exception(ended.exception())
    else:
        answer.set_result(ended.result())
    return answer


def _run(body: Callable[[], Any], factory: Callable[[], Any] | None = None) -> Any:
    with asyncio.Runner(loop_factory=factory or gateway_loop_factory()) as runner:
        return runner.run(body())


@pytest.fixture(params=["this-python", "newer"])
def _interpreter(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.param == "newer":
        monkeypatch.setattr(asyncio.BaseEventLoop, "run_in_executor", _answered_on_the_spot)


@pytest.mark.usefixtures("_interpreter")
@pytest.mark.parametrize("fails", [False, True], ids=["value", "error"])
def test_the_caller_resumes_after_what_its_thread_queued(fails: bool) -> None:
    async def body() -> list[str]:
        loop = asyncio.get_running_loop()
        order: list[str] = []

        async def started_before() -> None:
            order.append("task")

        def work() -> str:
            loop.call_soon_threadsafe(order.append, "queued call")
            if fails:
                raise LookupError("from the thread")
            return "value"

        task = asyncio.create_task(started_before())
        try:
            order.append(await loop.run_in_executor(_EndsFirst(), work))
        except LookupError as error:
            order.append(str(error))
        await task
        return order

    answer = "from the thread" if fails else "value"
    assert _run(body) == ["task", "queued call", answer]


def test_a_test_loop_answers_in_the_gateway_loops_order() -> None:
    """``conftest_loop_thread_answers.py`` applies here, or a test reads another order."""

    async def body() -> list[str]:
        loop = asyncio.get_running_loop()
        order: list[str] = []
        await loop.run_in_executor(
            _EndsFirst(), loop.call_soon_threadsafe, order.append, "queued call"
        )
        return [*order, "resumed"]

    assert _run(body, asyncio.new_event_loop) == ["queued call", "resumed"]


def _stock_answer(monkeypatch: pytest.MonkeyPatch, settle: Callable[[Any], None]) -> None:
    """The stock method gives a future *settle* has already acted on."""

    def run_in_executor(self: asyncio.AbstractEventLoop, *_: Any) -> asyncio.Future[Any]:
        answer = self.create_future()
        settle(answer)
        return answer

    monkeypatch.setattr(asyncio.BaseEventLoop, "run_in_executor", run_in_executor)


def test_an_unfinished_answer_is_returned_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[asyncio.Future[Any]] = []
    _stock_answer(monkeypatch, given.append)

    async def body() -> None:
        assert asyncio.get_running_loop().run_in_executor(None, int) is given[0]
        given[0].cancel()

    _run(body)


def test_a_cancelled_answer_cancels_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    _stock_answer(monkeypatch, lambda answer: answer.cancel())

    async def body() -> None:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.get_running_loop().run_in_executor(None, int)

    _run(body)


@pytest.mark.parametrize("fails", [False, True], ids=["value", "error"])
def test_a_caller_cancelled_before_its_turn_reports_nothing(
    monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    def settle(answer: asyncio.Future[Any]) -> None:
        if fails:
            answer.set_exception(LookupError("from the thread"))
        else:
            answer.set_result("value")

    _stock_answer(monkeypatch, settle)

    async def body() -> list[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        reported: list[dict[str, Any]] = []
        loop.set_exception_handler(lambda _loop, context: reported.append(context))
        queued = loop.run_in_executor(None, int)
        assert queued.cancel()
        await asyncio.sleep(0)
        assert queued.cancelled()
        del queued
        return reported

    assert _run(body) == []
