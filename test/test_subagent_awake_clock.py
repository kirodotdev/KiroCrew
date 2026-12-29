"""The sub-agent reaper's ages are measured on ``awake_now``, both sides (#32756).

On Windows ``time.monotonic()`` counts a host sleep and ``awake_now()`` does not.
Every age the reaper and its sweeps compare (run timeout, startup watchdogs, idle
stall, conversation TTL, stuck waves, digest holds) and the recovery-slot wait
must read the SAME clock as the stamp it subtracts, so these tests drive the two
clocks apart: ``time.monotonic()`` jumps by the whole sleep, ``awake_now()`` by
the awake time only.
"""

from __future__ import annotations

import ast
import asyncio
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from subagent_helpers import _mock_ctx_builder, _mock_sessions

from kiro_crew.subagent import SubagentInfo, SubagentManager

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

_AWAKE0 = 5_000.0
_SLEEP_SECS = 8 * 3600.0
_AWAKE_SECS = 60.0
_SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"


class _SleepCountingTime:
    """``time`` whose ``monotonic()`` counted the sleep, as Windows' does."""

    def __init__(self, mono: float) -> None:
        self._mono = mono

    def monotonic(self) -> float:
        return self._mono

    def __getattr__(self, name: str):
        return getattr(time, name)


def _manager() -> SubagentManager:
    manager = SubagentManager(
        sessions=_mock_sessions(),
        ctx_builder=_mock_ctx_builder(),
        is_yolo=lambda: True,
        default_timeout=1800,  # flake-ok: compared, not waited on
    )
    manager._fire_event = AsyncMock()  # type: ignore[method-assign]
    manager._force_reap = AsyncMock()  # type: ignore[method-assign]
    manager._conv_registry_rebuilt = True
    return manager


async def _one_sweep_after_a_sleep(manager: SubagentManager, awake_secs: float) -> None:
    """One reaper sweep once the host slept ``_SLEEP_SECS`` and was awake *awake_secs*."""
    clock = _SleepCountingTime(_AWAKE0 + _SLEEP_SECS + awake_secs)
    with (
        patch("kiro_crew.subagent.time", clock),
        patch("kiro_crew.subagent.awake_now", lambda: _AWAKE0 + awake_secs),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch(
            "asyncio.sleep",  # flake-ok: the loop's one exit; nothing here waits on a clock
            AsyncMock(side_effect=[None, asyncio.CancelledError]),
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await manager._reaper_loop()


def _executing(run_id: str) -> SubagentInfo:
    info = SubagentInfo(id=run_id, task="build the thing", agent="worker")
    info.turns = 1
    info.last_activity = time.time()
    info._started_mono = _AWAKE0
    info._exec_started_mono = _AWAKE0
    info._last_activity_mono = _AWAKE0
    return info


@pytest.mark.asyncio
async def test_a_sleep_longer_than_the_timeout_does_not_reap_the_run() -> None:
    manager = _manager()
    info = _executing("a1b2c3d4")
    manager._agents[info.id] = info

    await _one_sweep_after_a_sleep(manager, _AWAKE_SECS)

    manager._force_reap.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_run_awake_past_its_timeout_is_still_reaped() -> None:
    manager = _manager()
    info = _executing("a1b2c3d4")
    manager._agents[info.id] = info

    await _one_sweep_after_a_sleep(manager, 7200)

    manager._force_reap.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(("awake_secs", "released"), [(_AWAKE_SECS, False), (7 * 3600, True)])
async def test_a_conversation_ages_only_while_the_host_is_awake(awake_secs, released) -> None:
    manager = _manager()
    manager._conversations["subagent:a1b2c3d4"] = _AWAKE0
    manager.release_conversation_async = AsyncMock(  # type: ignore[method-assign]
        return_value=(True, "released")
    )

    await _one_sweep_after_a_sleep(manager, awake_secs)

    assert manager.release_conversation_async.await_count == int(released)


@pytest.mark.asyncio
async def test_every_reaper_stamp_writer_reads_the_awake_clock() -> None:
    manager = _manager()
    info = _executing("a1b2c3d4")
    clock = _SleepCountingTime(_AWAKE0 + _SLEEP_SECS)
    with (
        patch("kiro_crew.subagent.time", clock),
        patch("kiro_crew.subagent.awake_now", lambda: _AWAKE0 + _AWAKE_SECS),
    ):
        await manager._touch_activity(info)
        assert info._last_activity_mono == _AWAKE0 + _AWAKE_SECS
        manager._gate_wait_mark(info)()
        assert info._gate_wait_started_mono == _AWAKE0 + _AWAKE_SECS


# Every stamp an age above subtracts: an attribute of a run, or a registry the
# reaper sweeps.
_STAMP_ATTRS = frozenset(
    {
        "_started_mono",
        "_exec_started_mono",
        "_last_activity_mono",
        "_gate_wait_started_mono",
        "_first_stream_mono",
        "_exec_pause_started_mono",
        "_digest_held_at",
    }
)
_STAMP_REGISTRIES = frozenset({"_conversations", "_batch_progress_ts"})


def _stamp_target(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name) and node.id in _STAMP_ATTRS:
        return node.id
    if isinstance(node, ast.Attribute) and node.attr in _STAMP_ATTRS:
        return node.attr
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr in _STAMP_REGISTRIES
    ):
        return node.value.attr
    return None


def _reads_monotonic(node: ast.AST) -> bool:
    return any(
        isinstance(sub, ast.Attribute) and sub.attr in {"monotonic", "monotonic_ns"}
        for sub in ast.walk(node)
    )


def test_no_reaper_stamp_is_written_on_time_monotonic() -> None:
    roots = [_SRC / "subagent_manager", _SRC / "subagent_parts", _SRC / "slack"]
    offenders = []
    for path in sorted(p for root in roots for p in root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if node.value is None or not _reads_monotonic(node.value):
                    continue
                for target in targets:
                    name = _stamp_target(target)
                    if name:
                        offenders.append(f"{path.relative_to(_SRC)}:{node.lineno} {name}")
    assert offenders == []
