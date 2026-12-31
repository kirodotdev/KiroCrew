"""A run whose task id is not a valid git ref name still gets its isolated worktree.

``start_background`` mints ``<spec stem>_<ns>``, so a spec named ``My Spec.md`` gives a
task id with a space. The branch ``kirocrew/task/<task_id>`` is then rejected by git, and
the failure is non-fatal by design: the run would continue in the user's own checkout.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from conftest import requires_git
from kiro_crew import git_coord
from kiro_crew.taskrunner import TaskRun

pytestmark = requires_git


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "task_id", ["My Spec_123", "notes~1_2", "a..b_3", "q?_4", "x.lock", ".hid_5"]
)
async def test_worktree_is_created_for_a_task_id_that_is_not_a_ref_name(
    tmp_path: Path, task_id: str
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    await git_coord._git(str(repo), "init", "-b", "main")
    (repo / "README.md").write_text("# p\n", encoding="utf-8")
    await git_coord._git(str(repo), "add", "-A")
    await git_coord._git(str(repo), "commit", "-m", "initial")
    run = TaskRun(spec_path="/s.md", spec_content="s")
    run.task_id = task_id
    run.work_dir = str(repo)
    await git_coord.init_workspace(run)
    assert run.git_enabled
    assert run.work_dir != str(repo)
    assert Path(run.work_dir).is_dir()
    assert re.fullmatch(r"[A-Za-z0-9._-]+", Path(run.work_dir).name)


def test_ids_that_sanitize_alike_get_distinct_names() -> None:
    assert git_coord._branch_name("a b_1") != git_coord._branch_name("a?b_1")
    assert git_coord._worktree_dir("/r/p", "a b_1") != git_coord._worktree_dir("/r/p", "a?b_1")
    assert git_coord._branch_name("plain_9") == "kirocrew/task/plain_9"


_LONG_ID = "a" * 227 + "é_" + "1" * 19
_LONG_IDS = [
    pytest.param(_LONG_ID, id="249-bytes-with-accent"),
    pytest.param("a" * 120 + " " + "b" * 119 + "_" + "1" * 19, id="240-char-stem-with-space"),
]


@pytest.mark.parametrize("long_id", _LONG_IDS)
def test_a_long_rewritten_id_stays_within_a_file_name(long_id: str) -> None:
    for name in (
        git_coord._branch_name(long_id).rsplit("/", 1)[1],
        Path(git_coord._worktree_dir("/r/p", long_id)).name,
    ):
        assert len(name.encode()) + len(".lock") <= 255
    assert git_coord._branch_name(long_id) != git_coord._branch_name(long_id[:-1] + "2")


def test_a_long_task_id_leaves_room_for_the_repo_in_a_windows_git_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(git_coord.platform_compat, "IS_WINDOWS", True)
    valid_long_id = "b" * 120 + "_" + "1" * 19
    for task_id in (_LONG_ID, valid_long_id):
        name = Path(git_coord._worktree_dir("/r/p", task_id)).name
        assert len(name) <= 220 - len("\\.git\\worktrees\\") - 160
        assert name != Path(git_coord._worktree_dir("/r/p", task_id[:-1] + "2")).name
    assert git_coord._branch_name("plain_9") == "kirocrew/task/plain_9"


@pytest.mark.asyncio
@pytest.mark.parametrize("long_id", _LONG_IDS)
async def test_worktree_is_created_for_a_long_rewritten_id(tmp_path: Path, long_id: str) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    await git_coord._git(str(repo), "init", "-b", "main")
    (repo / "README.md").write_text("# p\n", encoding="utf-8")
    await git_coord._git(str(repo), "add", "-A")
    await git_coord._git(str(repo), "commit", "-m", "initial")
    run = TaskRun(spec_path="/s.md", spec_content="s")
    run.task_id = long_id
    run.work_dir = str(repo)
    await git_coord.init_workspace(run)
    assert run.git_enabled
    assert Path(run.work_dir).is_dir()
