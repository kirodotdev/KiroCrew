"""Runtime fabric: a pass answers on the one thread that opened it, for one operation.

A path check that is held until the end of a pass must not reach a thread that goes on
after the pass, nor stay open while an operation waits for the event loop. One storage
job of the crew log writer is one pass.
"""

from __future__ import annotations

import ast
import contextvars
import gc
import itertools
import weakref
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
import source_corpus

from kiro_crew.crew_log.writer import CrewLogWriter
from kiro_crew.resolved_pass import once_per_pass, resolved_pass
from kiro_crew.testing.wait import default_timeout

on = pytest.mark.usefixtures("runtime_fabric_on")
off = pytest.mark.usefixtures("runtime_fabric_off")

#: Each call of the check that is not answered by a pass gives the next number.
Check = Callable[[], int]


@pytest.fixture
def check() -> Check:
    numbers = itertools.count()
    return lambda: once_per_pass(("a folder",), lambda: next(numbers))


def _on_a_thread(ask: Check) -> int:
    """*ask* on a helper thread, in a copy of this context, as ``asyncio.to_thread`` runs it."""
    with ThreadPoolExecutor(1) as helper:
        return helper.submit(contextvars.copy_context().run, ask).result(default_timeout())


@on
def test_a_thread_started_during_a_pass_checks_for_itself(check):
    with resolved_pass():
        first = check()
        assert _on_a_thread(check) != first
        assert check() == first


@on
def test_a_thread_started_during_a_pass_opens_and_ends_its_own(check):
    def in_a_pass() -> int:
        with resolved_pass():
            found = check()
            assert check() == found
        return found

    with resolved_pass():
        first = check()
        assert _on_a_thread(in_a_pass) != first
        assert check() == first


@on
def test_a_context_copied_during_a_pass_holds_nothing_once_it_has_ended(check):
    with resolved_pass():
        check()
        copied = contextvars.copy_context()
    assert copied.run(check) != copied.run(check)


@off
def test_off_a_copied_context_takes_the_pass_along(check):
    with resolved_pass():
        first = check()
        assert _on_a_thread(check) == first


@on
def test_a_nested_pass_is_the_outer_one_and_a_failed_one_has_ended(check):
    with resolved_pass():
        first = check()
        with resolved_pass():
            assert check() == first
        assert check() == first
    assert check() != first

    with pytest.raises(OSError, match="disk full"), resolved_pass():
        failed = check()
        raise OSError("disk full")
    assert check() != failed


def _asked_in_one_job(check: Check, fault: BaseException | None) -> list[int]:
    """What the two checks of one writer job were given; the job then ends in *fault*."""
    asked: list[int] = []

    def job() -> None:
        asked.extend((check(), check()))
        if fault is not None:
            raise fault

    writer = CrewLogWriter(lambda _unit: None, executor=None)
    assert writer._run_job(job, "a record") is (None if fault is None else type(fault))
    return asked


@on
@pytest.mark.parametrize("fault", [None, OSError("disk full")], ids=["lands", "fails"])
def test_one_writer_job_is_one_pass(check, fault):
    first, second = _asked_in_one_job(check, fault)
    assert first == second
    assert check() != first
    assert _asked_in_one_job(check, fault)[0] != first


@pytest.fixture
def no_collector() -> Iterator[None]:
    """Only the last reference going away frees an object in here."""
    gc.disable()
    yield
    gc.enable()


@on
@pytest.mark.usefixtures("no_collector")
def test_what_a_failed_writer_job_held_is_freed_when_it_returns():
    """The handle a job appends through gives up its lease when nothing refers to it."""

    class Handle:
        pass

    handles: list[weakref.ref[Handle]] = []

    def job() -> None:
        handle = Handle()
        handles.append(weakref.ref(handle))
        raise OSError("disk full")

    writer = CrewLogWriter(lambda _unit: None, executor=None)
    assert writer._run_job(job, "a record") is OSError
    assert [handle() for handle in handles] == [None]


@off
def test_off_a_writer_job_opens_no_pass(check):
    first, second = _asked_in_one_job(check, None)
    assert first != second


_OPENERS = ("resolved_pass", "resolved_home_for_pass", "in_one_pass")


def _coroutines_that_open_a_pass(source: str) -> list[str]:
    """The ``async def`` names in *source* that open a pass in their own body or wear one."""

    def named(node: ast.AST) -> str:
        return getattr(node, "attr", getattr(node, "id", "")).lstrip("_")

    def own(node: ast.AST) -> list[ast.AST]:
        inner = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        found = [c for c in ast.iter_child_nodes(node) if not isinstance(c, inner)]
        return found + [deeper for child in found for deeper in own(child)]

    return [
        function.name
        for function in ast.walk(ast.parse(source))
        if isinstance(function, ast.AsyncFunctionDef)
        if any(named(worn) in _OPENERS for worn in function.decorator_list)
        or any(isinstance(n, ast.Call) and named(n.func) in _OPENERS for n in own(function))
    ]


def test_no_coroutine_opens_a_pass():
    """A pass opened in a coroutine would stay open across its waits for the event loop."""
    found = {
        path.name: names
        for path, text in source_corpus.iter_candidate_sources(require_any=_OPENERS)
        if (names := _coroutines_that_open_a_pass(text))
    }
    assert found == {}


def test_the_scan_finds_a_coroutine_that_opens_a_pass():
    source = (
        "async def held():\n    with resolved_pass():\n        await x()\n"
        "@_in_one_pass\nasync def worn(): ...\n"
        "async def fine():\n    def job():\n        with paths.resolved_home_for_pass(): ...\n"
        "    await to_thread(job)\n"
    )
    assert _coroutines_that_open_a_pass(source) == ["held", "worn"]
