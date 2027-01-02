"""The conductor board is resolved off the event loop in the batch retry, on the
route's retry and on the start pass after a restart."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import work_ledger
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric


@pytest.fixture
def board_threads(monkeypatch, tmp_path: Path) -> list[int]:
    seen: list[int] = []

    def board(key: str) -> Path:
        seen.append(threading.get_ident())
        return tmp_path

    monkeypatch.setattr(work_ledger, "conductor_dir", board)
    monkeypatch.setattr(work_ledger, "list_work_items", lambda key: [])
    monkeypatch.setattr(batch, "stored_specs", lambda board, closed, unreadable: {})
    return seen


def test_retry_unbound_resolves_the_board_off_the_loop(board_threads) -> None:
    async def run() -> int:
        await fabric.retry_unbound_as(SimpleNamespace(), "key", None, "retry", dry_run=True)
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert board_threads and all(tid != loop_thread for tid in board_threads)


def test_the_start_pass_resolves_the_board_off_the_loop(monkeypatch, board_threads) -> None:
    monkeypatch.setattr(fabric, "batch_board_ready", lambda key: True)
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.effective_session_key", lambda slot: "key")
    state = SimpleNamespace(_slots={"a": SimpleNamespace(key="a")})

    async def run() -> int:
        await batch.restart_unstarted(state)
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert board_threads and all(tid != loop_thread for tid in board_threads)


def test_a_board_error_reaches_the_caller(monkeypatch) -> None:
    def broken(key: str) -> None:
        raise OSError("no board")

    monkeypatch.setattr(work_ledger, "conductor_dir", broken)
    with pytest.raises(OSError):
        asyncio.run(fabric.retry_unbound_as(SimpleNamespace(), "key", None, "retry", dry_run=True))
