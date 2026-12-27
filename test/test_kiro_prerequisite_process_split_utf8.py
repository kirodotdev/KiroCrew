"""A character a pipe read splits is decoded whole by the confined runner.

``_run_process`` reads each pipe in 4096-byte chunks. Decoding each chunk on its own
turned a UTF-8 character that straddled two reads into two replacement characters,
so a tool path like ``/opt/José/...`` came back changed while the JSON around it
still parsed (``env_mise._run_mise`` reads mise's answer through this runner).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kiro_crew import kiro_prerequisite as prerequisite_module
from kiro_crew import platform_compat
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


class _ChunkedStream:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def read(self, _size: int) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""


class _DoneProcess:
    def __init__(self, stdout: list[bytes]) -> None:
        self.pid = UNALLOCATABLE_PID
        self.returncode: int | None = None
        self.stdout = _ChunkedStream(stdout)
        self.stderr = _ChunkedStream([])

    async def wait(self) -> int:
        self.returncode = 0
        return 0

    def terminate(self) -> None:  # pragma: no cover - the run ends on its own
        pass

    def kill(self) -> None:  # pragma: no cover - the run ends on its own
        pass


@pytest.mark.asyncio
async def test_a_character_split_across_reads_comes_back_whole(monkeypatch) -> None:
    head = b"/opt/Jos" + b"\xc3"  # the first byte of "é" ends this read
    tail = b"\xa9/bin/node\n"

    async def spawn(*_argv: str, **_kwargs: Any) -> Any:
        return _DoneProcess([head, tail])

    async def prepare(argv: list[str], **_kwargs: Any) -> tuple[list[str], dict, None]:
        return argv, {}, None

    async def kill_tree(_pid: int, _signal: int) -> None:
        return None

    monkeypatch.setattr(platform_compat, "IS_POSIX", True)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "kill_process_tree_async", kill_tree)
    monkeypatch.setattr(platform_compat, "trusted_system_bin", lambda name: name)
    monkeypatch.setattr(prerequisite_module, "_prepare_sandboxed_spawn", prepare)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    result = await prerequisite_module._run_process(
        "/fixed/mise", ["which", "node"], env={}, timeout_secs=FALLBACK_TIMEOUT_SECS
    )

    assert result.returncode == 0
    assert result.output == "/opt/José/bin/node\n"
