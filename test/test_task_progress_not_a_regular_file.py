"""A progress save writes TASK_PROGRESS.md only when that name is a regular file.

The file sits in the spec folder, which an agent session may write, and the save
runs in the gateway. So a symbolic link at the name must not get its target
rewritten, and a FIFO there must not hold the save waiting for a reader.
"""

from __future__ import annotations

import logging
import os
import stat
import threading
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew import platform_compat, task_reporter
from kiro_crew.task_models import PROGRESS_FILE, Project, Task, TaskStatus
from kiro_crew.task_reporter import load_checkpoint, save_progress
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import default_timeout

_needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are a POSIX shape")

_ORIGINAL = b"ORIGINAL-CONTENT\n"


def _run(tmp_path: Path) -> Project:
    spec = tmp_path / "spec.md"
    spec.write_text("# spec\n", encoding="utf-8")
    tasks = [Task(index=1, title="step 1", description="", status=TaskStatus.PASSED)]
    return Project(spec_path=str(spec), spec_content="# spec\n", tasks=tasks, status="running")


def _refusals(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "kiro_crew.task_reporter" and record.levelno == logging.WARNING
    ]


def _save_in_a_thread(run: Project, fifo: Path) -> bool:
    """Run the save on a thread; True when it was still waiting at the bound."""
    saver = threading.Thread(target=save_progress, args=(run,), daemon=True)
    saver.start()
    saver.join(default_timeout())
    held = saver.is_alive()
    if held:
        # A reader lets the held open return, so the thread ends with the test.
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        try:
            saver.join(default_timeout())
        finally:
            os.close(reader)
    return held


@requires_symlinks
def test_a_link_at_the_name_keeps_its_target(tmp_path, caplog):
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.txt"
    victim.write_bytes(_ORIGINAL)
    project = tmp_path / "project"
    project.mkdir()
    link = project / PROGRESS_FILE
    link.symlink_to(victim)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.task_reporter"):
        save_progress(_run(project))

    assert victim.read_bytes() == _ORIGINAL
    assert link.is_symlink()
    assert len(_refusals(caplog)) == 1
    assert "is not a regular file" in _refusals(caplog)[0]


@requires_symlinks
def test_a_link_to_a_missing_file_does_not_create_it(tmp_path):
    target = tmp_path / "outside-created.txt"
    link = tmp_path / PROGRESS_FILE
    link.symlink_to(target)

    save_progress(_run(tmp_path))

    assert not target.exists()
    assert link.is_symlink()


def test_a_link_to_a_folder_keeps_its_target(tmp_path, caplog):
    target = tmp_path / "folder"
    target.mkdir()
    kept = target / "kept.txt"
    kept.write_bytes(_ORIGINAL)
    link = tmp_path / PROGRESS_FILE
    make_dir_link(link, target)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.task_reporter"):
        save_progress(_run(tmp_path))

    assert kept.read_bytes() == _ORIGINAL
    assert link.samefile(target)
    assert len(_refusals(caplog)) == 1


@_needs_fifo
def test_a_fifo_with_no_reader_does_not_hold_the_save(tmp_path, caplog):
    fifo = tmp_path / PROGRESS_FILE
    os.mkfifo(fifo)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.task_reporter"):
        held = _save_in_a_thread(_run(tmp_path), fifo)

    assert not held, "the save waited for a reader on the FIFO"
    assert stat.S_ISFIFO(os.lstat(fifo).st_mode)
    assert len(_refusals(caplog)) == 1


@_needs_fifo
def test_a_fifo_with_a_reader_is_refused_on_its_descriptor(tmp_path, caplog):
    fifo = tmp_path / PROGRESS_FILE
    os.mkfifo(fifo)
    run = _run(tmp_path)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        with caplog.at_level(logging.WARNING, logger="kiro_crew.task_reporter"):
            save_progress(run)
        # The writer is closed and wrote nothing, so the read meets end of file.
        assert os.read(reader, 1) == b""
    finally:
        os.close(reader)

    assert len(_refusals(caplog)) == 1


def test_a_directory_at_the_name_is_left_alone(tmp_path, caplog):
    folder = tmp_path / PROGRESS_FILE
    folder.mkdir()
    (folder / "kept.txt").write_bytes(_ORIGINAL)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.task_reporter"):
        save_progress(_run(tmp_path))

    assert (folder / "kept.txt").read_bytes() == _ORIGINAL
    assert len(_refusals(caplog)) == 1


@pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="os.open cannot open a directory on Windows; the test above runs the real open there",
)
def test_a_directory_the_open_returns_is_refused_and_closed(tmp_path, monkeypatch, caplog):
    """Windows can open a directory at the name, so the open is made to return one here."""
    folder = tmp_path / PROGRESS_FILE
    folder.mkdir()
    run = _run(tmp_path)
    opened: list[int] = []
    closed: list[int] = []
    real_close = os.close

    def open_the_directory(path, mode=0o600):
        opened.append(os.open(path, os.O_RDONLY))
        return opened[-1]

    def close_and_record(fd):
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(task_reporter.platform_compat, "open_create_no_reparse", open_the_directory)
    with monkeypatch.context() as spied:
        spied.setattr(os, "close", close_and_record)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.task_reporter"):
            save_progress(run)

    assert len(_refusals(caplog)) == 1
    assert opened and opened[0] in closed


def test_a_regular_file_is_created_then_rewritten_in_place(tmp_path, caplog):
    run = _run(tmp_path)
    progress = tmp_path / PROGRESS_FILE

    with caplog.at_level(logging.WARNING, logger="kiro_crew.task_reporter"):
        save_progress(run)
        first = os.stat(progress)
        run.status = "completed"
        save_progress(run)

    assert _refusals(caplog) == []
    assert "**Status:** completed" in progress.read_text(encoding="utf-8")
    assert load_checkpoint(Path(run.spec_path)) == {"step 1"}
    # Rewritten in place: the second save did not replace the file.
    assert os.stat(progress).st_ino == first.st_ino
