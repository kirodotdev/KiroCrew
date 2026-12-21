"""An engine that dies on ``EPERM, uv_cwd`` is a folder denial, not a start to retry."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp import runtime_spawn_entry as entry
from kiro_crew.acp.session_handle import AcpRuntimeDead, AcpRuntimeError

DENIED = (
    "process exited (rc=1) during initialize stderr_tail: at process.cwd | "
    "kas exit code=1 reason=unhandledRejection: EPERM: operation not permitted, uv_cwd"
)


def _runtime(error: Exception) -> MagicMock:
    rt = MagicMock()
    rt._harness.bundle_engine_version = "1"
    rt._remote_workspace = None
    rt._spawn_admitted_rederiving_once = AsyncMock(side_effect=error)
    rt._revive_after_failed_start = AsyncMock(return_value=True)
    return rt


@pytest.mark.asyncio
async def test_folder_denial_names_the_folder_and_is_not_retried(monkeypatch):
    waits: list[float] = []

    async def record(secs: float) -> None:
        waits.append(secs)

    monkeypatch.setattr(entry, "_retry_wait", record)
    rt = _runtime(AcpRuntimeDead(DENIED))

    with pytest.raises(AcpRuntimeError) as excinfo:
        await entry._spawn_retrying_engine_in_place(rt)

    assert str(excinfo.value) == entry.ENGINE_FOLDER_DENIED
    assert rt._spawn_admitted_rederiving_once.await_count == 1
    assert waits == []


@pytest.mark.asyncio
async def test_other_engine_deaths_keep_the_generic_message(monkeypatch):
    monkeypatch.setattr(entry, "_retry_wait", AsyncMock())
    rt = _runtime(AcpRuntimeDead("process exited (rc=1) during initialize"))

    with pytest.raises(AcpRuntimeError) as excinfo:
        await entry._spawn_retrying_engine_in_place(rt)

    assert str(excinfo.value) == entry.ENGINE_DID_NOT_START
    assert rt._spawn_admitted_rederiving_once.await_count == entry.ENGINE_RETRIES + 1
