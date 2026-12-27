"""Tests for session_workspace and context_summarizer."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture
def fake_config_dir(tmp_path):
    with patch("kiro_crew.session_workspace.config_dir", return_value=tmp_path):
        yield tmp_path


def test_workspace_dir_creates_directory(fake_config_dir):
    from kiro_crew.session_workspace import workspace_dir

    d = workspace_dir("test-session")
    assert d.exists()
    assert d.name == "test-session"


def test_write_and_read_result(fake_config_dir):
    from kiro_crew.session_workspace import read_result, write_result

    write_result("s1", "abc", "hello world")
    assert read_result("s1", "abc") == "hello world"


def test_append_result(fake_config_dir):
    from kiro_crew.session_workspace import append_result, read_result

    append_result("s1", "abc", "chunk1")
    append_result("s1", "abc", "chunk2")
    assert read_result("s1", "abc") == "chunk1chunk2"


def test_read_missing_returns_empty(fake_config_dir):
    from kiro_crew.session_workspace import read_result

    assert read_result("s1", "nonexistent") == ""


def test_list_results(fake_config_dir):
    from kiro_crew.session_workspace import list_results, write_result

    write_result("s1", "abc", "result1")
    write_result("s1", "def", "result2")
    results = list_results("s1")
    assert len(results) == 2
    assert results[0]["agent_id"] == "abc"
    assert results[1]["agent_id"] == "def"


def test_list_results_skips_file_removed_after_scan(fake_config_dir, monkeypatch):
    from kiro_crew.session_workspace import list_results, write_result

    write_result("s1", "gone", "result")
    original_glob = Path.glob

    def deleting_glob(path, pattern):
        for match in original_glob(path, pattern):
            match.unlink()
            yield match

    monkeypatch.setattr(Path, "glob", deleting_glob)

    assert list_results("s1") == []


def test_history_roundtrip(fake_config_dir):
    from kiro_crew.session_workspace import append_history, load_history

    append_history("s1", {"role": "user", "content": "hello"})
    append_history("s1", {"role": "assistant", "content": "hi"})
    entries = load_history("s1")
    assert len(entries) == 2
    assert entries[0]["content"] == "hello"


def test_cleanup(fake_config_dir):
    from kiro_crew.session_workspace import cleanup, workspace_dir, write_result

    write_result("s1", "abc", "data")
    assert workspace_dir("s1").exists()
    cleanup("s1")
    assert not (fake_config_dir / "sessions" / "s1").exists()


def test_invalid_session_id_rejected(fake_config_dir):
    from kiro_crew.session_workspace import workspace_dir

    with pytest.raises(ValueError):
        workspace_dir("../../../etc")


def test_invalid_agent_id_rejected(fake_config_dir):
    from kiro_crew.session_workspace import write_result

    with pytest.raises(ValueError):
        write_result("s1", "../../etc/passwd", "evil")


def test_dot_id_is_rejected_so_cleanup_cannot_remove_every_workspace(fake_config_dir):
    from kiro_crew.session_workspace import cleanup, is_valid_id, workspace_dir

    workspace_dir("s1")
    assert not is_valid_id(".")
    with pytest.raises(ValueError):
        cleanup(".")
    assert (fake_config_dir / "sessions" / "s1").exists()


# A read names its folder from the request, so it must create nothing.
@pytest.mark.parametrize("sid", ["s-read", "telegram_-100777.jsonl", "telegram_-100777.jsonl.lock"])
def test_reads_create_no_session_folder(fake_config_dir, sid):
    from kiro_crew.session_workspace import read_result, result_path

    assert read_result(sid, "x") == ""
    assert result_path(sid, "x") == fake_config_dir / "sessions" / sid / "agent-x.md"
    assert not (fake_config_dir / "sessions" / sid).exists()


def test_writers_still_create_the_owner_only_folder(fake_config_dir):
    from kiro_crew.session_workspace import append_result, write_result

    assert write_result("w1", "a", "x").read_text(encoding="utf-8") == "x"
    assert append_result("w2", "a", "y").read_text(encoding="utf-8") == "y"
    assert (fake_config_dir / "sessions" / "w1").is_dir()
    assert (fake_config_dir / "sessions" / "w2").is_dir()


def test_the_terminal_cleanup_unlink_needs_no_folder(fake_config_dir):
    """``subagent_manager/terminal.py`` runs ``_ws_result_path(slot, id).unlink(missing_ok=True)``."""
    from kiro_crew.session_workspace import write_result
    from kiro_crew.subagent import _ws_result_path  # the name terminal.py imports

    _ws_result_path("never-written", "a1").unlink(missing_ok=True)
    assert not (fake_config_dir / "sessions" / "never-written").exists()

    written = write_result("slot", "a2", "done")
    _ws_result_path("slot", "a2").unlink(missing_ok=True)
    assert not written.exists()


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="POSIX FIFO and symlinks")
@pytest.mark.parametrize("kind", ["file", "fifo", "link-to-file"])
def test_a_workspace_name_that_is_not_a_folder_is_refused_before_a_response(fake_config_dir, kind):
    """The stream route calls ``result_path`` before it answers, so it fails before a 200."""
    import os

    from kiro_crew.session_workspace import read_result, result_path

    sessions = fake_config_dir / "sessions"
    sessions.mkdir()
    name = sessions / "telegram_-1.jsonl"
    if kind == "file":
        name.write_text("{}\n", encoding="utf-8")
    elif kind == "fifo":
        os.mkfifo(name)
    else:
        (sessions / "real.jsonl").write_text("{}\n", encoding="utf-8")
        name.symlink_to(sessions / "real.jsonl")
    with pytest.raises(NotADirectoryError):
        result_path("telegram_-1.jsonl", "a")
    with pytest.raises(NotADirectoryError):
        read_result("telegram_-1.jsonl", "a")
    assert not name.is_dir()


@pytest.mark.skipif(not hasattr(__import__("os"), "symlink"), reason="symlinks")
def test_a_dangling_workspace_link_still_reads_as_missing(fake_config_dir):
    from kiro_crew.session_workspace import read_result, result_path

    sessions = fake_config_dir / "sessions"
    sessions.mkdir()
    (sessions / "gone").symlink_to(sessions / "nowhere")
    assert result_path("gone", "a") == sessions / "gone" / "agent-a.md"
    assert read_result("gone", "a") == ""
