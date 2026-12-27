"""A run is named and a failed test's output is cut off the event loop, keeping no credential.

``auto_name`` reads the whole spec for credentials, and ``run_tests`` reads the whole
failing output, so both run in a worker thread. A workflow preview counts only the
characters it shows.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from redaction_structured_cases import PEM_BEGIN
from taskrunner_helpers import _make_mock_sessions

from kiro_crew import task_executor
from kiro_crew.dashboard.workflow_inject import _summarize
from kiro_crew.task_executor import run_tests
from kiro_crew.task_models import Project, Task
from kiro_crew.taskrunner import TaskRunner
from kiro_crew.testing.synthetic_credentials import synth

_KEPT = 2000
_BEFORE = 1024 + 16000


def _naming_spy(ticked: threading.Event, threads: list[int]):
    """An ``auto_name`` that returns only once the event loop has turned meanwhile."""

    def name(*_args, **_kwargs) -> str:
        threads.append(threading.get_ident())
        assert ticked.wait(5), "the event loop did not turn while the run was named"
        return "named"

    return name


async def _tick(ticked: threading.Event) -> None:
    await asyncio.sleep(0.01)
    ticked.set()


@pytest.mark.asyncio
async def test_a_run_is_named_while_the_event_loop_keeps_turning(tmp_path: Path) -> None:
    spec = tmp_path / "spec.md"
    spec.write_text("# Task: Off loop\n## Steps\n1. Do thing\n   - run: echo hi", encoding="utf-8")
    ticked, threads = threading.Event(), []
    runner = TaskRunner(sessions=_make_mock_sessions(), work_dir=tmp_path / "work")
    ticker = asyncio.create_task(_tick(ticked))
    with (
        patch("kiro_crew.taskrunner.auto_name", _naming_spy(ticked, threads)),
        patch.object(runner, "_execute_tasks", new_callable=AsyncMock, return_value=True),
    ):
        run = await runner.run(spec)
    await ticker
    assert run.name == "named"
    assert threads and threading.get_ident() not in threads


@pytest.mark.asyncio
async def test_a_run_reads_the_run_table_after_it_is_named(tmp_path: Path) -> None:
    """What the run takes from a placeholder is read after naming, so a placeholder set
    while the run is named is the one it takes from."""
    spec = tmp_path / "spec.md"
    spec.write_text("# Task: Off loop\n## Steps\n1. Do thing\n   - run: echo hi", encoding="utf-8")
    runner = TaskRunner(sessions=_make_mock_sessions(), work_dir=tmp_path / "work")
    loop = asyncio.get_running_loop()

    def name(*_args, **_kwargs) -> str:
        placed = threading.Event()

        def place() -> None:
            runner._runs["r1"] = Project(
                spec_path=str(spec), spec_content="", task_id="r1", agent="kept"
            )
            placed.set()

        loop.call_soon_threadsafe(place)
        assert placed.wait(5)
        return "named"

    with (
        patch("kiro_crew.taskrunner.auto_name", name),
        patch.object(runner, "_execute_tasks", new_callable=AsyncMock, return_value=True),
    ):
        run = await runner.run(spec, task_id="r1")
    assert run.agent == "kept"


@pytest.mark.asyncio
async def test_a_plan_is_named_while_the_event_loop_keeps_turning(tmp_path: Path) -> None:
    ticked, threads = threading.Event(), []
    runner = TaskRunner(sessions=_make_mock_sessions(), work_dir=tmp_path / "work")

    async def decompose(_self, _text, _work_dir, _task_id, **_kw):
        return [Task(index=1, title="T", description="d")]

    ticker = asyncio.create_task(_tick(ticked))
    with (
        patch("kiro_crew.taskrunner.auto_name", _naming_spy(ticked, threads)),
        patch.object(TaskRunner, "_decompose", decompose),
    ):
        run = await runner.plan(input_text="ship it", source="text")
    await ticker
    assert run.name == "named"
    assert threads and threading.get_ident() not in threads


def test_a_workflow_preview_does_not_count_its_mark() -> None:
    body = _summarize({"status": "finished", "run_id": "r1", "result": "x" * 5000})
    assert "truncated: first 0 of" in body


@pytest.fixture()
def _plain_spawn(monkeypatch):
    """The test command runs without the OS sandbox: these tests are about its output."""
    import os

    async def _plain(argv, **_kw):
        return list(argv), dict(os.environ), None

    monkeypatch.setattr(task_executor, "sandboxed_spawn_argv_async", _plain)


class _FailedChild:
    """A test command that has already printed *text* and exited 1: no real process."""

    returncode = 1

    def __init__(self, text: str) -> None:
        self._out = text.encode()

    async def communicate(self) -> tuple[bytes, None]:
        return self._out, None


async def _failed_output(tmp_path: Path, text: str) -> str:
    async def _spawn(*_argv, **_kw):
        return _FailedChild(text)

    with patch.object(task_executor, "create_subprocess_limited", _spawn):
        ok, output = await run_tests([sys.executable, "-c", "pass"], tmp_path)
    assert ok is False
    return output


@pytest.mark.asyncio
@pytest.mark.usefixtures("_plain_spawn")
async def test_a_long_cookie_line_keeps_no_session_value_in_a_failed_test(tmp_path: Path) -> None:
    pairs = [f"pref{i}=v{i}" for i in range(4000)]
    session = synth(40, seed=21)
    pairs[-40] = f"session={session}"
    text = "log line\n" * 50 + "Cookie: " + "; ".join(pairs) + "\nFAILED test_x\n"
    assert len(text) > _BEFORE + _KEPT
    output = await _failed_output(tmp_path, text)
    assert session[:12] not in output


@pytest.mark.asyncio
@pytest.mark.usefixtures("_plain_spawn")
async def test_a_key_line_across_the_read_window_keeps_no_body_in_a_failed_test(
    tmp_path: Path,
) -> None:
    tail = "\nFAILED test_x\n"
    lead = "log line\n" * 20
    # The text is as long as puts the read window's left edge 10 characters into BEGIN.
    size = len(lead) + 10 + _BEFORE + _KEPT
    lines = [synth(64, seed=s) for s in range(size // 65 + 1)]
    body = "\n".join(lines)[: size - len(lead) - len(PEM_BEGIN) - 1 - len(tail)]
    lines = body.split("\n")
    text = lead + PEM_BEGIN + "\n" + body + tail
    window = len(text) - _KEPT - _BEFORE
    assert len(lead) < window < len(lead) + len(PEM_BEGIN)
    output = await _failed_output(tmp_path, text)
    assert not [line for line in lines if line[:16] in output]
