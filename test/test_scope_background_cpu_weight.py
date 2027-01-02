"""A background agent engine's scope gets the lower CPU weight; a person's keeps it.

Beside a 1x300 batch a person's new chat took 24-55 s against 3.4 s alone, on a
host with 1% idle CPU: the person's engine and its MCP servers shared the CPU
evenly with every worker engine. The background weight is a share under
contention only, so it changes no other property of the scope.
"""

from __future__ import annotations

import contextvars
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import kiro_crew.sandbox as sb
from kiro_crew import cpu_lane
from kiro_crew.acp import launch_fabric
from kiro_crew.start_priority import StartPriority

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")  # the fabric's own behaviour


@pytest.fixture(autouse=True)
def _reset_state():
    sb._CGROUP_SCOPE_PROBE = None
    sb._CGROUP_WARNED = False
    yield
    sb._CGROUP_SCOPE_PROBE = None
    sb._CGROUP_WARNED = False


def _scope(raw: dict | None, *, cpu: bool = True) -> list[str]:
    with (
        patch("kiro_crew.sandbox._probe_cgroup_scope", return_value=(True, "test")),
        patch("kiro_crew.platform_compat.trusted_system_bin", return_value="/usr/bin/systemd-run"),
        patch("kiro_crew.sandbox._reconcile_slice_memory_high_off_thread"),
        patch("kiro_crew.sandbox._cpu_controller_delegated", return_value=cpu),
        patch(
            "kiro_crew.config.loader._raw_config",
            return_value={} if raw is None else {"resource_limits": raw},
        ),
    ):
        return sb.background_scope_argv(sb.cgroup_scope_argv(["kiro-cli", "acp"]))


def _weight(argv: list[str]) -> int | None:
    values = [a for a in argv if a.startswith("CPUWeight=")]
    return int(values[0].split("=", 1)[1]) if values else None


def test_a_background_scope_takes_the_background_weight_and_nothing_else_changes():
    with (
        patch("kiro_crew.sandbox._probe_cgroup_scope", return_value=(True, "test")),
        patch("kiro_crew.platform_compat.trusted_system_bin", return_value="/usr/bin/systemd-run"),
        patch("kiro_crew.sandbox._reconcile_slice_memory_high_off_thread"),
        patch("kiro_crew.sandbox._cpu_controller_delegated", return_value=True),
        patch("kiro_crew.config.loader._raw_config", return_value={}),
    ):
        person = sb.cgroup_scope_argv(["kiro-cli", "acp"])
    background = _scope(None)
    assert _weight(person) == sb._CGROUP_DEFAULT_CPU_WEIGHT
    assert _weight(background) == sb._CGROUP_DEFAULT_BACKGROUND_CPU_WEIGHT
    assert [a for a in background if not a.startswith("CPUWeight=")] == [
        a for a in person if not a.startswith("CPUWeight=")
    ]
    assert not any(a.startswith("CPUQuota=") for a in background)


@pytest.mark.parametrize(
    "raw, want",
    [
        ({"background_cpu_weight": 0}, 50),  # a stored 0 keeps the agent weight
        ({"background_cpu_weight": 10}, 10),
        ({"background_cpu_weight": 500}, 50),  # never above the agent weight
        ({"cpu_weight": 200, "background_cpu_weight": 0}, 200),
    ],
)
def test_the_setting_picks_the_weight_and_a_stored_zero_keeps_the_agent_weight(raw, want):
    assert _weight(_scope(raw)) == want


def test_no_delegated_cpu_controller_leaves_the_scope_as_it_is():
    assert _weight(_scope(None, cpu=False)) is None
    assert sb.background_scope_argv(["kiro-cli", "acp"]) == ["kiro-cli", "acp"]


def test_the_engine_class_is_its_placements():
    """A person's start (lane FOREGROUND) keeps the weight; any other start, and a
    runtime built for background work, takes the background one."""

    def decide(priority: StartPriority, background_qos: bool) -> bool:
        cpu_lane.set_priority(priority)
        return launch_fabric.no_person_waits(SimpleNamespace(_background_qos=background_qos))

    run = lambda *a: contextvars.copy_context().run(decide, *a)  # noqa: E731
    assert run(StartPriority.FOREGROUND, False) is False
    assert run(StartPriority.BACKGROUND, False) is True
    assert run(StartPriority.FOREGROUND, True) is True
