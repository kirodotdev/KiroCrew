"""Fork into a new folder: the new chat opens in a git worktree of its own.

``POST /api/chat/slots/{slot}/fork`` with ``worktree: true`` makes that worktree
through ``handlers.worktree.create_worktree``, the code ``POST /api/worktree/create``
runs, on a new branch at the source checkout's own commit. The source's folder keeps
its branch, its uncommitted edit and its untracked file, a fork refused for any reason
makes no worktree, and the copy's ``[PROJECT]`` line names every folder its copied rows
point at.
"""

from __future__ import annotations

import json
import os
import subprocess

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from chat_test_helpers import _make_app, _make_state

from kiro_crew.context_assembly.turn import project_line, rail_parts
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import worktree as wt
from kiro_crew.dashboard.handlers.files import api_dashboard_config
from kiro_crew.fork_copy import sources_of
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _git(*args: str, cwd) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return proc.stdout.strip()


def _passthrough_spawn(argv, mode="standard", **kw):
    """git runs unsandboxed: this file tests the fork, and test_worktree_create the sandbox."""
    return list(argv), {}, None


@pytest.fixture(autouse=True)
def _unsandboxed_git(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setattr(wt, "config_hook_disable_args_sandboxed", lambda *a, **kw: ())
    _floor_monkeypatch.setattr(wt, "sandboxed_spawn_argv", _passthrough_spawn)
    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)


@pytest.fixture
def repo(tmp_path):
    """A repo checked out on ``feature``, one commit past ``main``, with work not committed."""
    root = tmp_path / "proj"
    root.mkdir()
    _git("init", "-q", "-b", "main", cwd=root)
    for key, value in (("user.email", "test@example.com"), ("user.name", "Test"), ("gc.auto", "0")):
        _git("config", key, value, cwd=root)
    (root / "README.md").write_text("one\n")
    _git("add", "README.md", cwd=root)
    _git("commit", "-q", "-m", "one", cwd=root)
    _git("switch", "-q", "-c", "feature", cwd=root)
    (root / "README.md").write_text("two\n")
    _git("commit", "-q", "-am", "two", cwd=root)
    (root / "README.md").write_text("three, not committed\n")
    (root / "notes.txt").write_text("untracked\n")
    return root


def _seeded_state(tmp_path, project, *, app: str = ""):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("parent", app=app)
    slot.append("user", "hello", "msg msg-u", meta={"mid": "m-user"})
    slot.append("assistant", "hi", "msg msg-a", meta={"mid": "m-reply"})
    slot._resumed_count = len(slot.messages)
    slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    slot.project = str(project)
    return state


def _as(app_name: str):
    @web.middleware
    async def _claims(request, handler):
        request["app"] = app_name
        return await handler(request)

    return _claims


def _as_internal(seen):
    @web.middleware
    async def _claims(request, handler):
        request["internal_auth"] = True
        request.pop("app", None)
        request.pop("user", None)
        request.pop("is_dashboard_user", None)
        try:
            return await handler(request)
        finally:
            seen["internal_auth"] = request.get("internal_auth")

    return _claims


def _rail(project: str, session_key: str) -> str:
    """The per-turn context rail a turn of *session_key* in *project* carries."""
    return "".join(
        rail_parts(
            project=project,
            context_groups=None,
            board_tags=None,
            minimal_context=False,
            folder_path=None,
            session_key=session_key,
            agent=None,
            request_prefix_context=None,
        )
    )


_COPY_LINE = "is a separate git worktree of"


def _worktrees(root) -> list[str]:
    return [
        line.split(" ", 1)[1]
        for line in _git("worktree", "list", "--porcelain", cwd=root).splitlines()
        if line.startswith("worktree ")
    ]


@pytest.mark.asyncio
async def test_the_fork_opens_in_a_new_worktree_at_the_sources_commit(tmp_path, repo) -> None:
    state = _seeded_state(tmp_path, repo)
    source_head = _git("rev-parse", "HEAD", cwd=repo)
    source_status = _git("status", "--porcelain", cwd=repo)

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={"worktree": True})
        body = await resp.json()

    assert resp.status == 200, body
    child = state._slots[body["key"]]
    copy = child.project
    assert os.path.realpath(copy) in [os.path.realpath(p) for p in _worktrees(repo)]
    assert os.path.realpath(copy) != os.path.realpath(repo)
    assert child._project_picked is True
    assert _git("branch", "--show-current", cwd=copy).startswith("fork-")
    assert _git("rev-parse", "HEAD", cwd=copy) == source_head
    # The copy holds the commit only; the source's own work stays with the source.
    with open(os.path.join(copy, "README.md"), encoding="utf-8") as readme:
        assert readme.read() == "two\n"
    assert not os.path.exists(os.path.join(copy, "notes.txt"))
    assert _git("branch", "--show-current", cwd=repo) == "feature"
    assert _git("status", "--porcelain", cwd=repo) == source_status
    assert (repo / "README.md").read_text() == "three, not committed\n"
    assert state._slots["parent"].project == str(repo)
    # The copied rows name the source's absolute paths, so the copy's [PROJECT] line says
    # where they point: the line its delivery slot sends again after a restart or a cancel.
    key = effective_session_key(child)
    line = project_line(project=copy, context_groups=None, session_key=key)
    assert f"{copy} {_COPY_LINE} {repo}, on its own branch." in line
    assert f"edit files only under {copy}, never under {repo}." in line
    for _turn in range(2):
        assert line in _rail(copy, key)


@pytest.mark.asyncio
async def test_a_plain_fork_keeps_the_sources_folder(tmp_path, repo) -> None:
    state = _seeded_state(tmp_path, repo)

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={})
        body = await resp.json()

    assert resp.status == 200, body
    child = state._slots[body["key"]]
    assert child.project == str(repo)
    assert len(_worktrees(repo)) == 1
    assert _COPY_LINE not in _rail(child.project, effective_session_key(child))


@pytest.mark.parametrize(
    "name, worktree, source",
    [
        ("proj-wt-fork-0a1b2c3d", True, True),
        ("proj-wt-fork-0a1b2c3d", False, True),
        ("proj-wt-fork-0a1b2c3d", True, False),
        ("proj-wt-feature", True, True),
    ],
    ids=["a-copy", "not-a-linked-worktree", "source-gone", "not-a-fork-name"],
)
def test_only_a_forks_own_copy_names_a_source(tmp_path, name, worktree, source) -> None:
    copy = tmp_path / name
    copy.mkdir()
    if worktree:
        (copy / ".git").write_text("gitdir: elsewhere\n")
    if source:
        (tmp_path / "proj" / ".git").mkdir(parents=True)
    expected = [str(tmp_path / "proj")] if (worktree and source and "fork" in name) else []
    assert sources_of(str(copy)) == expected
    assert (_COPY_LINE in _rail(str(copy), "dashboard:x")) is bool(expected)


def test_a_fork_of_a_copy_names_every_folder_its_rows_came_from(tmp_path) -> None:
    """Rows copied twice name paths in both earlier folders, so the line names both."""
    source = tmp_path / "proj"
    (source / ".git").mkdir(parents=True)
    first = tmp_path / "proj-wt-fork-0a1b2c3d"
    second = tmp_path / "proj-wt-fork-0a1b2c3d-wt-fork-4e5f6a7b"
    for copy in (first, second):
        copy.mkdir()
        (copy / ".git").write_text("gitdir: elsewhere\n")

    assert sources_of(str(second)) == [str(first), str(source)]
    line = project_line(project=str(second), context_groups=None, session_key="dashboard:x")
    assert f"{second} {_COPY_LINE} {first}, on its own branch." in line
    assert f"A path under {first} or {source} in earlier messages" in line
    assert f"never under {first} or {source}." in line
    assert f"Uncommitted changes in {first} or {source} were not copied here." in line

    # The first copy removed with `git worktree remove`: the rows still name the source.
    (first / ".git").unlink()
    first.rmdir()
    assert sources_of(str(second)) == [str(source)]


@pytest.mark.asyncio
async def test_the_dashboard_config_says_this_gateway_forks_into_a_worktree() -> None:
    """The entry needs this read-only key: an older fork route ignores ``worktree``."""
    resp = await api_dashboard_config(make_mocked_request("GET", "/api/dashboard/config"))
    assert json.loads(resp.text)["fork_worktree"] is True


@pytest.mark.asyncio
async def test_a_refused_fork_makes_no_worktree(tmp_path, repo) -> None:
    state = _seeded_state(tmp_path, repo)

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/parent/fork", json={"worktree": True, "at_message_id": "gone"}
        )
        body = await resp.json()

    assert (resp.status, body["code"]) == (409, "fork_message_not_found")
    assert len(_worktrees(repo)) == 1
    assert _git("branch", "--list", "fork-*", cwd=repo) == ""
    assert list(state._slots) == ["parent"]


@pytest.mark.asyncio
async def test_an_app_cannot_fork_its_chat_into_a_worktree(tmp_path, repo) -> None:
    """The callers ``POST /api/worktree/create`` refuses are refused here too."""
    state = _seeded_state(tmp_path, repo, app="some-app")
    app = _make_app(state)
    app.middlewares.insert(0, _as("some-app"))

    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={"worktree": True})

    assert resp.status == 403
    assert len(_worktrees(repo)) == 1
    assert list(state._slots) == ["parent"]


@pytest.mark.asyncio
async def test_an_internal_caller_cannot_fork_its_chat_into_a_worktree(
    tmp_path, repo, _floor_monkeypatch
) -> None:
    state = _seeded_state(tmp_path, repo)
    app = _make_app(state)
    seen = {}
    audits = []

    class _Audit:
        def log_api_access(self, **kw):
            audits.append(kw)

    _floor_monkeypatch.setattr("kiro_crew.dashboard.chat_fork_worktree.sel", lambda: _Audit())
    app.middlewares.insert(1, _as_internal(seen))

    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={"worktree": True})
        body = await resp.json()

    assert (resp.status, body["code"]) == (403, "owner_only")
    assert seen == {"internal_auth": True}
    assert len(audits) == 1
    assert (audits[0]["operation"], audits[0]["outcome"]) == ("worktree_create", "denied")
    assert len(_worktrees(repo)) == 1
    assert _git("branch", "--list", "fork-*", cwd=repo) == ""
    assert list(state._slots) == ["parent"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "project, worktree, code, error",
    [
        ("", True, None, "repo and branch are required"),
        ("repo", "yes", "invalid_field_type", "worktree must be a boolean"),
    ],
    ids=["no-project", "not-a-boolean"],
)
async def test_a_fork_that_cannot_have_its_own_copy_is_refused(
    tmp_path, repo, project, worktree, code, error
) -> None:
    state = _seeded_state(tmp_path, repo if project else "")

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={"worktree": worktree})
        body = await resp.json()

    assert (resp.status, body.get("code"), body["error"]) == (400, code, error)
    assert list(state._slots) == ["parent"]
    assert len(_worktrees(repo)) == 1


@pytest.mark.asyncio
async def test_a_repository_with_no_commit_yet_is_refused_with_what_to_do(tmp_path) -> None:
    """The copy starts at the checkout's commit; before the first one the notice says so."""
    root = tmp_path / "fresh"
    root.mkdir()
    _git("init", "-q", "-b", "main", cwd=root)
    (root / "notes.txt").write_text("not committed\n")
    state = _seeded_state(tmp_path, root)

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={"worktree": True})
        body = await resp.json()

    assert (resp.status, body["error"]) == (
        400,
        "This project has no commit yet. Commit once, then fork again.",
    )
    assert list(state._slots) == ["parent"]
    assert len(_worktrees(root)) == 1
    assert (root / "notes.txt").read_text() == "not committed\n"
