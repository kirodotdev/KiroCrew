"""The Git tab's first listing after a restart seeds from the chat's whole transcript.

A restored slot holds only the newest ``_WINDOW_ROWS`` rows of its transcript in
memory. The first ``GET /api/project/git/repos`` for it seeds the repository
list from the transcript's ``file_changes`` rows; these tests pin that an edit
older than that window still seeds its repository (as the Files tab's Edited
view lists it), that the read runs off the loop, and that a failed read says
the list may be short instead of reading as complete.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from git_maintenance_helpers import git_maintenance_off_entries
from redaction_structured_cases import github_classic

from kiro_crew.dashboard import git_repo_touches as touches
from kiro_crew.dashboard.chat_persistence import restore_open_slots
from kiro_crew.dashboard.chat_persistence_parts.slot_builders import _WINDOW_ROWS
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.dashboard.handlers import api_project_git_repos
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

KEY = "chat-1-repos"


@pytest.fixture(autouse=True)
def ceiling_at_tmp_path(tmp_path, _floor_monkeypatch) -> None:
    _floor_monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))


def _init_repo(path):
    path.mkdir(parents=True)
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    env.update(git_maintenance_off_entries(env))
    subprocess.run(
        ["git", "init", "-q", str(path)],
        check=True,
        capture_output=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return path


def _real(path) -> str:
    return os.path.realpath(str(path))


def _write_transcript(tmp_path, edits_then_filler) -> None:
    """Append each edit (a path), a row's meta (a dict) or a run of plain rows (an int)."""
    seed = _make_state(tmp_path / "sessions")
    history_key = _history_key_for(KEY)
    log = seed.conversation_log
    log.append(history_key, "user", "work in the repos")
    for item in edits_then_filler:
        if isinstance(item, int):
            for i in range(item):
                log.append(history_key, "user" if i % 2 == 0 else "assistant", f"row {i}")
        elif isinstance(item, dict):
            log.append(history_key, "assistant", "edited", extra_meta=item)
        else:
            meta = {"file_changes": [{"path": str(item)}]}
            log.append(history_key, "assistant", "edited", extra_meta=meta)
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": [KEY], "ts": 0.0}), encoding="utf-8"
    )


async def _restored(tmp_path, items):
    # Off the loop, as the gateway writes a transcript.
    await asyncio.to_thread(_write_transcript, tmp_path, items)
    state = _make_state(tmp_path / "sessions")
    assert restore_open_slots(state) == 1
    return state


async def _listings(state, count: int = 1) -> list[dict]:
    app = web.Application()
    app["state"] = state
    app.router.add_get("/api/project/git/repos", api_project_git_repos)
    bodies = []
    with patch("kiro_crew.dashboard.handlers.sel") as sel:
        sel.return_value = MagicMock()
        async with TestClient(TestServer(app)) as client:
            for _ in range(count):
                resp = await client.get(f"/api/project/git/repos?slot={KEY}")
                assert resp.status == 200
                bodies.append(await resp.json())
    return bodies


def _paths(body) -> list[str]:
    return [row["path"] for row in body["repos"]]


@pytest.mark.asyncio
async def test_restored_slot_lists_a_repo_edited_before_its_newest_window(tmp_path):
    old_repo = _init_repo(tmp_path / "old-repo")
    new_repo = _init_repo(tmp_path / "new-repo")
    state = await _restored(tmp_path, [old_repo / "a.py", _WINDOW_ROWS, new_repo / "b.py"])
    (body,) = await _listings(state)

    # The restore holds only the newest window of rows in memory.
    assert len(state.get_slot(KEY).messages) <= _WINDOW_ROWS
    # Both repositories the chat edited, newest first; before the fix the one
    # edited before the window is missing and nothing says the list is short.
    assert _paths(body) == [_real(new_repo), _real(old_repo)], body
    assert body["listed"] == 2
    assert body["incomplete"] is False


@pytest.mark.asyncio
async def test_an_edit_in_both_reads_keeps_its_newest_place(tmp_path):
    """A row on disk and in the window folds into one root at its newest edit."""
    a = _init_repo(tmp_path / "a")
    b = _init_repo(tmp_path / "b")
    state = await _restored(tmp_path, [a / "1.py", _WINDOW_ROWS, b / "f.py", a / "2.py"])
    (body,) = await _listings(state)
    assert _paths(body) == [_real(a), _real(b)]
    assert state.get_slot(KEY)._git_repos == [_real(b), _real(a)]


@pytest.mark.asyncio
async def test_a_row_not_saved_yet_still_seeds(tmp_path):
    saved = _init_repo(tmp_path / "saved")
    unsaved = _init_repo(tmp_path / "unsaved")
    state = await _restored(tmp_path, [saved / "f.py"])
    slot = state.get_slot(KEY)
    # In memory only: the turn's row has not reached the transcript file.
    slot.messages.append(
        {"role": "assistant", "meta": {"file_changes": [{"path": str(unsaved / "g.py")}]}}
    )
    (body,) = await _listings(state)
    assert _paths(body) == [_real(unsaved), _real(saved)]


@pytest.mark.asyncio
async def test_an_edit_in_a_size_rotated_head_is_seeded(tmp_path, monkeypatch):
    archived = _init_repo(tmp_path / "archived")
    live = _init_repo(tmp_path / "live")
    state = await _restored(tmp_path, [live / "f.py"])
    row = {"role": "assistant", "meta": {"file_changes": [{"path": str(archived / "a.py")}]}}
    monkeypatch.setattr(state.conversation_log, "read_rotated_messages", lambda key: [row])
    (body,) = await _listings(state)
    assert _paths(body) == [_real(live), _real(archived)]


@pytest.mark.asyncio
async def test_an_unreadable_transcript_lists_the_window_and_says_it_is_short(
    tmp_path, monkeypatch
):
    old_repo = _init_repo(tmp_path / "old-repo")
    new_repo = _init_repo(tmp_path / "new-repo")
    state = await _restored(tmp_path, [old_repo / "a.py", _WINDOW_ROWS, new_repo / "b.py"])
    state.get_slot(KEY).messages  # load the window before the read starts failing

    def unreadable(key):
        raise OSError("transcript unreadable")

    monkeypatch.setattr(state.conversation_log, "read_file_change_messages", unreadable)
    first, second = await _listings(state, count=2)
    assert _paths(first) == [_real(new_repo)]
    assert first["incomplete"] is True
    # The loss is sticky: the seed ran once and the list stays short.
    assert second["incomplete"] is True


@pytest.mark.asyncio
async def test_the_whole_chain_read_runs_once_and_off_the_loop(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path / "repo")
    state = await _restored(tmp_path, [repo / "f.py"])
    log = state.conversation_log
    loop_thread = threading.get_ident()
    reads: list[int] = []
    real = log.read_file_change_messages

    def counted(key, *args, **kwargs):
        reads.append(threading.get_ident())
        return real(key, *args, **kwargs)

    monkeypatch.setattr(log, "read_file_change_messages", counted)
    first, second = await _listings(state, count=2)
    assert _paths(first) == _paths(second) == [_real(repo)]
    assert len(reads) == 1 and reads[0] != loop_thread


@pytest.mark.asyncio
async def test_a_seed_past_its_path_cap_from_old_rows_is_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(touches, "_MAX_SEED_PATHS", 1)
    repo = _init_repo(tmp_path / "repo")
    state = await _restored(tmp_path, [repo / "old.py", _WINDOW_ROWS, repo / "new.py"])
    (body,) = await _listings(state)
    assert _paths(body) == [_real(repo)]
    assert body["incomplete"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", ["sensitive", "masked"])
async def test_a_refused_root_from_an_old_row_is_still_left_out(tmp_path, monkeypatch, refused):
    if refused == "sensitive":
        bad = _init_repo(tmp_path / "sensitive-repo")
        monkeypatch.setattr(touches, "is_sensitive_canonical_path", lambda p: p == _real(bad))
    else:
        # A GitHub token with a valid checksum, so the credential redactor masks it.
        bad = _init_repo(tmp_path / github_classic(seed=29))
    new_repo = _init_repo(tmp_path / "new-repo")
    state = await _restored(tmp_path, [bad / "a.py", _WINDOW_ROWS, new_repo / "b.py"])
    (body,) = await _listings(state)
    assert _paths(body) == [_real(new_repo)]
    assert str(bad.name) not in json.dumps(body)
    if refused == "masked":
        # The old row did reach the checks: the refusal is announced.
        assert body["incomplete"] is True
    else:
        assert state.get_slot(KEY)._git_repos == [_real(new_repo)]


@pytest.mark.asyncio
async def test_an_old_row_that_left_files_out_marks_the_seed_incomplete(tmp_path):
    old_repo = _init_repo(tmp_path / "old-repo")
    new_repo = _init_repo(tmp_path / "new-repo")
    capped = {"file_changes": [{"path": str(old_repo / "a.py")}], "file_changes_omitted_files": 3}
    state = await _restored(tmp_path, [capped, _WINDOW_ROWS, new_repo / "b.py"])
    (body,) = await _listings(state)
    assert _paths(body) == [_real(new_repo), _real(old_repo)]
    assert body["incomplete"] is True
