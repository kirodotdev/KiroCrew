"""A patch of a child-stop name on ``kiro_crew.acp.launch`` reaches the moved code."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp import launch


def _host(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        _shared_scratch=tmp_path,
        _discard_bound_workspace=AsyncMock(),
        _discard_sandbox_cleanup=MagicMock(),
    )


async def _refused(func, *args):
    return True


@pytest.mark.asyncio
async def test_a_patched_stop_child_reaches_the_moved_caller(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew.acp import launch_child_stop  # an owner only this head has

    stop = AsyncMock()
    monkeypatch.setattr(launch, "_stop_child", stop)
    assert launch_child_stop._stop_child is stop
    with pytest.raises(launch.AcpError):
        await launch._stop_a_child_that_mounted_a_refused_tree(
            _host(tmp_path), MagicMock(), MagicMock(), False, _refused, MagicMock(), "tok"
        )
    stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_patched_cwd_move_reaches_the_moved_caller(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew.acp import launch_child_stop  # an owner only this head has

    leave = AsyncMock()
    monkeypatch.setattr(launch, "_stop_child", AsyncMock())
    monkeypatch.setattr(launch, "_leave_a_refused_scratch_cwd", leave)
    assert launch_child_stop._leave_a_refused_scratch_cwd is leave
    with pytest.raises(launch.AcpError):
        await launch._stop_a_child_that_mounted_a_refused_tree(
            _host(tmp_path), MagicMock(), MagicMock(), True, _refused, MagicMock(), "tok"
        )
    leave.assert_awaited_once()
