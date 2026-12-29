"""``taskrunner.test_command`` naming a ``.cmd`` shim starts on Windows."""

from __future__ import annotations

import asyncio
import ntpath
import shutil
from pathlib import Path

import pytest

from kiro_crew import platform_compat, task_executor

NPM_SHIM = "D:\\Outils partagés\\nodejs\\npm.CMD"


class _FakeProcess:
    pid = 4242
    returncode = 0

    async def communicate(self):
        return b"1 passed\n", None

    async def wait(self):
        return 0


@pytest.fixture
def windows_spawn(monkeypatch):
    """CreateProcess: a bare name gets ``.exe`` appended and nothing else."""
    started: list[tuple[str, ...]] = []
    prepared: list[list[str]] = []

    async def fake_create_subprocess(*argv, **kwargs):
        program = argv[0]
        if not ntpath.dirname(program) and not program.lower().endswith(".exe"):
            raise FileNotFoundError(2, "The system cannot find the file specified", program)
        started.append(argv)
        return _FakeProcess()

    async def fake_prepare(argv, **kwargs):
        prepared.append(list(argv))
        return list(argv), {"PATH": "C:\\Windows\\System32"}, None

    async def fake_reap(proc):
        return None

    def fake_which(name, *args, **kwargs):
        return NPM_SHIM if name.lower() in ("npm", "npm.cmd") else None

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(task_executor, "create_subprocess_limited", fake_create_subprocess)
    monkeypatch.setattr(task_executor, "sandboxed_spawn_argv_async", fake_prepare)
    monkeypatch.setattr(task_executor, "_reap_process_group", fake_reap)
    monkeypatch.setattr(shutil, "which", fake_which)
    return started, prepared


def test_a_bare_cmd_shim_program_is_started_by_its_resolved_path(
    windows_spawn, tmp_path: Path
) -> None:
    started, prepared = windows_spawn
    success, output = asyncio.run(task_executor.run_tests(["npm", "test"], tmp_path))

    assert (success, output) == (True, "1 passed\n")
    assert started == [(NPM_SHIM, "test")]
    assert prepared == [["npm", "test"], [NPM_SHIM, "test"]]


@pytest.mark.parametrize(
    "found",
    [None, ".\\nosuchtool.cmd", "C:\\tools\\nosuchtool.JS"],
    ids=["found-nowhere", "relative-hit", "not-a-batch-file"],
)
def test_a_name_with_no_absolute_batch_file_still_reads_as_not_started(
    windows_spawn, monkeypatch, tmp_path: Path, found
) -> None:
    started, _ = windows_spawn
    monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: found)
    success, output = asyncio.run(task_executor.run_tests(["nosuchtool", "test"], tmp_path))

    assert success is None
    assert "could not start" in output
    assert started == []


def test_a_program_that_starts_is_never_looked_up(
    windows_spawn, monkeypatch, tmp_path: Path
) -> None:
    started, _ = windows_spawn
    monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: NPM_SHIM)
    success, _ = asyncio.run(task_executor.run_tests(["pytest.exe", "-q"], tmp_path))

    assert success is True
    assert started == [("pytest.exe", "-q")]


def test_a_batch_file_that_still_does_not_start_is_tried_once(
    windows_spawn, monkeypatch, tmp_path: Path
) -> None:
    _, prepared = windows_spawn

    async def vanished(*argv, **kwargs):
        raise FileNotFoundError(2, "The system cannot find the file specified", argv[0])

    monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: NPM_SHIM)
    monkeypatch.setattr(task_executor, "create_subprocess_limited", vanished)
    success, output = asyncio.run(task_executor.run_tests(["npm", "test"], tmp_path))

    assert success is None
    assert "could not start" in output
    assert prepared == [["npm", "test"], [NPM_SHIM, "test"]]
