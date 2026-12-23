"""Every source adapter under ``kiro_crew.event_handlers`` honours the core's contracts.

Each module there exports ``SOURCE`` and ``build_for_conformance(make_run)``, which
returns its registry over injected runs plus one sample event per binding. Through
it, every binding's handler is held to the ``Handler`` protocol (an ``Outcome``
for a result, an error ``Outcome`` carrying the same exception, cancellation
passed through) and every event to the versioned envelope.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import pkgutil

import pytest

import kiro_crew.event_handlers as handlers_pkg
from kiro_crew.event_core import EVENT_VERSION, Event, EventRouter, Handler, NullRuntime, Outcome
from kiro_crew.testing.wait import await_until

MODULES = sorted(
    f"{handlers_pkg.__name__}.{info.name}" for info in pkgutil.iter_modules(handlers_pkg.__path__)
)


def test_there_is_at_least_one_source_module() -> None:
    assert f"{handlers_pkg.__name__}.cron" in MODULES


@pytest.fixture(params=MODULES)
def source(request):
    module = importlib.import_module(request.param)
    assert isinstance(getattr(module, "SOURCE", None), str), f"{request.param} names no SOURCE"
    assert callable(
        getattr(module, "build_for_conformance", None)
    ), f"{request.param} exports no build_for_conformance(make_run)"
    return module


def _build(module, behaviour):
    def make_run(name: str):
        async def run(arg):
            return await behaviour(name, arg)

        return run

    return module.build_for_conformance(make_run)


@pytest.mark.asyncio
async def test_every_event_is_a_versioned_envelope_of_its_source(source) -> None:
    async def ok(name, arg):
        return name

    registry, events = _build(source, ok)
    assert registry.source == source.SOURCE
    assert events, "a source shows at least one sample event"
    for evt in events:
        assert isinstance(evt, Event)
        assert (evt.version, evt.source) == (EVENT_VERSION, source.SOURCE)
        assert evt.id and evt.kind and evt.resource_id


@pytest.mark.asyncio
async def test_every_binding_is_reached_by_its_sample_event(source) -> None:
    async def ok(name, arg):
        return name

    registry, events = _build(source, ok)
    reached = {registry.resolve(evt).name for evt in events}
    assert reached == set(registry.names())


@pytest.mark.asyncio
async def test_every_handler_is_a_handler_returning_an_outcome(source) -> None:
    async def ok(name, arg):
        return ("ran", name)

    registry, events = _build(source, ok)
    router = EventRouter(registry)
    for binding in registry:
        assert isinstance(binding.handler, Handler)
        assert binding.handler.name == binding.name
        assert inspect.iscoroutinefunction(binding.handler.handle)
    for evt in events:
        binding = registry.resolve(evt)
        outcome = await router.dispatch(evt)
        assert isinstance(outcome, Outcome)
        assert outcome.is_accepted and outcome.result == ("ran", binding.name)


@pytest.mark.asyncio
async def test_every_handler_returns_an_error_outcome_with_the_same_exception(source) -> None:
    raised: dict[str, BaseException] = {}

    async def boom(name, arg):
        raised[name] = RuntimeError(name)
        raise raised[name]

    registry, events = _build(source, boom)
    for evt in events:
        binding = registry.resolve(evt)
        outcome = await binding.handler.handle(evt, NullRuntime())
        assert outcome.status == "error"
        assert outcome.error is raised[binding.name]


@pytest.mark.asyncio
async def test_every_handler_passes_cancellation_through(source) -> None:
    started = asyncio.Event()

    async def hang(name, arg):
        started.set()
        await asyncio.Event().wait()

    registry, events = _build(source, hang)
    for evt in events:
        started.clear()
        task = asyncio.create_task(registry.resolve(evt).handler.handle(evt, NullRuntime()))
        await await_until(started)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
