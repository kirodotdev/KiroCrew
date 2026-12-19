"""Main's own tests for ``test_host_isolation_floor_restores.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

from logging.handlers import QueueListener

import pytest
from host_isolation_floor_helpers import (
    _root,
)


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


# ── driving the floor's own between-test restores ─────────────────────────


def _autouse_marker(definition):
    return getattr(definition, "_fixture_function_marker", None) or getattr(
        definition, "_pytestfixturefunction", None
    )


def _autouse_floor_generator(name: str):
    """The plain generator function behind one of the rootdir conftest's per-test floors.

    The floor tests below drive one setup -> teardown cycle of the REAL floor code,
    which is what lets a SINGLE test observe the restore the floor performs between
    tests. An injector/observer pair cannot do that reliably: pytest-split partitions
    the collected suite into shard groups BEFORE xdist runs, so it can place the two
    halves in different CI shards regardless of any ``xdist_group`` mark, and an
    observer whose meaning depends on which test ran before it is unprovable in a
    sharded run.

    Asserts the floor is still ARMED on the way through: its guarantee is that it
    fires around every test, and one demoted to a plain helper would still pass a
    direct drive. Armed means one of two things. It is an autouse fixture of the
    rootdir conftest; or it is a ``@floor_guard`` the conftest binds, placed in a
    sealed segment whose fixture is a function-scoped autouse fixture of the conftest.
    """
    definition = getattr(_root, name)
    marker = _autouse_marker(definition)
    if marker is not None:
        assert marker.autouse, f"conftest.{name} is not an autouse fixture, so its floor is unarmed"
        return getattr(definition, "__wrapped__", definition)
    floors = _root.FLOORS
    # A copy of the conftest loaded by path defines its own function objects, so the
    # floor is matched by its compiled code, which is equal across copies of one source.
    registered = floors.registry.get(name)
    assert (
        registered is not None and registered.__code__ == definition.__code__
    ), f"conftest.{name} is not a registered floor"
    segment = next(
        (i for i, guards in enumerate(floors.sealed_segments()) if registered in guards), None
    )
    assert segment is not None, f"conftest.{name} is in no segment, so nothing runs it"
    runner = getattr(_root, _root.FLOOR_SEGMENT_FIXTURES[segment])
    runner_marker = _autouse_marker(runner)
    assert (
        runner_marker is not None and runner_marker.autouse and runner_marker.scope == "function"
    ), f"the fixture that runs conftest.{name} is not autouse around every test"
    return definition


def _listener_thread_alive(listener: QueueListener) -> bool:
    """Whether the listener's drain thread is still running.

    ``QueueListener.stop`` joins the thread and then drops the handle, so a stopped
    listener reports ``None`` here. Checked rather than trusting the cleared slot: the
    leak this floor absorbs is the live thread and the descriptor it holds, and dropping
    the reference alone would satisfy every assertion about the slot while leaking both.
    """
    thread = getattr(listener, "_thread", None)
    return thread is not None and thread.is_alive()


# ── the logging record factory ─────────────────────────────────────────────


# ── logger levels ──────────────────────────────────────────────────────────


# ── the CLI log queue listener ─────────────────────────────────────────────


# ── the CLI's gateway.log append handlers ─────────────────────────────────────


class TestBootWiredGlobalsGoBack:
    """``DashboardState.__init__`` wires three module globals that pin the state.

    The share-tree reader, the parent-project resolver and the decisions runner factory
    each close over the state or its ``sessions``. A gateway sets them once; in a worker
    the last test's state, with every ``MagicMock`` call it recorded, lived until the next
    test built one (~300 MiB after the 2,000-slot scale tests).
    ``conftest._restore_boot_wired_globals`` puts them back; driven directly here.
    """

    @staticmethod
    def _values() -> list[object]:
        from kiro_crew import subagent
        from kiro_crew.acp import chat_runtime_sharing
        from kiro_crew.decisions import impl_llm

        return [
            chat_runtime_sharing._tree_placement_reader,
            subagent._parent_project_resolver,
            impl_llm._runner_factory,
        ]

    def test_a_state_built_in_the_cycle_leaves_the_inherited_values(
        self, tmp_path, monkeypatch
    ) -> None:
        from unittest.mock import MagicMock

        from chat_runner_coverage_helpers import _state

        from kiro_crew import subagent
        from kiro_crew.acp import chat_runtime_sharing
        from kiro_crew.decisions import impl_llm

        inherited = object()
        monkeypatch.setattr(chat_runtime_sharing, "_tree_placement_reader", inherited)
        monkeypatch.setattr(subagent, "_parent_project_resolver", inherited)
        monkeypatch.setattr(impl_llm, "_runner_factory", inherited)

        cycle = _autouse_floor_generator("_restore_boot_wired_globals")()
        next(cycle)  # snapshot, taken while the sentinel holds every slot

        # A sub-agent manager is what makes the state wire the parent-project resolver.
        _state(tmp_path, subagents=MagicMock())
        assert all(value is not inherited for value in self._values()), (
            "DashboardState no longer wires one of these seams; drop it from " "_BOOT_WIRED_GLOBALS"
        )

        with pytest.raises(StopIteration):
            next(cycle)  # the restore under test
        assert self._values() == [inherited] * 3


# ── the adoption pin table's caches are re-filled after a test changes them ──


# ── the skills loaders a test opens are closed at its teardown ────────────


def _skills_loader(tmp_path, name: str):
    from kiro_crew.skills import SkillsLoader

    return SkillsLoader(skills_path=tmp_path / name, install_builtins=False)


# ── a truststore injection into ssl is lifted before every test ────────────


def _setup_floor(name: str):
    """The plain function the rootdir conftest's ``pytest_runtest_setup`` calls as *name*.

    Asserts the call is still there: the floor's guarantee is that it runs before every
    test's fixtures, and one dropped from the hook would still pass a direct call.
    """
    assert (
        name in _root.pytest_runtest_setup.__code__.co_names
    ), f"conftest.pytest_runtest_setup does not call {name}, so nothing runs it before a test"
    return getattr(_root, name)
