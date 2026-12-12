"""A process death reaches the one layer that subscribes to it (``runtime_death.subscribe``).

The record every tenant pulls is pinned in ``test_runtime_death_is_a_process_event.py``;
this file pins the push: a listener hears each death once, after the record is stored,
and nothing it does can break the death path.
"""

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew import runtime_death
from kiro_crew.acp.runtime import AcpRuntime


@pytest.fixture(autouse=True)
def _clean_death_state():
    runtime_death._reset_for_tests()
    yield
    runtime_death._reset_for_tests()


def _runtime() -> AcpRuntime:
    rt = AcpRuntime(memory_mode="persistent")
    rt._process = SimpleNamespace(returncode=-15, stdin=None)
    rt._session_queues["s0"] = asyncio.Queue()
    return rt


def test_a_subscriber_hears_each_death_once():
    heard: list[tuple[object, runtime_death.RuntimeDeath, bool]] = []
    runtime_death.subscribe(
        lambda runtime, death: heard.append(
            (runtime, death, runtime_death.death_of(runtime) is death)
        )
    )
    rt = _runtime()

    rt._mark_dead(rt._exit_reason(-15))
    rt._mark_dead("a later path noticing the same death")

    assert len(heard) == 1
    runtime, death, stored_first = heard[0]
    assert runtime is rt
    assert stored_first, "the listener runs after the record is stored"
    assert rt.is_alive() is False


def test_a_failing_subscriber_breaks_nothing():
    later: list[object] = []

    def broken(_runtime, _death):
        raise RuntimeError("listener bug")

    runtime_death.subscribe(broken)
    runtime_death.subscribe(lambda runtime, _death: later.append(runtime))
    rt = _runtime()

    rt._mark_dead(rt._exit_reason(-15))

    assert runtime_death.death_of(rt) is not None
    assert later == [rt]


def test_an_unsubscribed_listener_hears_nothing():
    heard: list[object] = []
    unsubscribe = runtime_death.subscribe(lambda runtime, _death: heard.append(runtime))

    unsubscribe()
    unsubscribe()
    rt = _runtime()
    rt._mark_dead(rt._exit_reason(-15))

    assert heard == []


def test_the_test_reset_drops_every_subscriber():
    heard: list[object] = []
    runtime_death.subscribe(lambda runtime, _death: heard.append(runtime))

    runtime_death._reset_for_tests()
    rt = _runtime()
    rt._mark_dead(rt._exit_reason(-15))

    assert heard == []
