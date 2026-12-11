"""Dashboard readers of a path they resolved themselves keep working through a resolver stall.

Each site here resolves the path itself (``os.path.realpath`` or ``Path.resolve``) on a
worker and asks the canonical gate about the result, which answers inline off the event
loop. A stall cooldown over a healthy path's prefix therefore does not read as a
sensitive match, and a path on the fence is still refused. The recents and favourites
lists, and worktree create's new copy, ask it only about a path already in its canonical
spelling and keep the bounded gate for any other. Every site is run the way the dashboard
runs it: on a worker thread, or through the HTTP handler that offloads it.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from test_artifacts_handlers_coverage import _doc_change
from test_artifacts_handlers_coverage import _FakeLog as _ChatLog
from test_artifacts_handlers_coverage import _req as _artifact_request
from test_dashboard_worktree_coverage import _make_app as _worktree_app
from test_project_git_status_log import _git  # noqa: F401
from test_project_git_status_log import _make_app as _git_app
from test_project_git_status_log import _repo_template, repo  # noqa: F401
from test_project_tree import (  # noqa: F401
    _make_app,
    mock_sel,
    passthrough_sandbox,
    plain_project,
)
from theme_install_helpers import _make_theme

from conftest import make_dir_link, requires_symlinks
from kiro_crew import artifacts as art_mod
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard import chat_handlers, git_repo_touches, handlers
from kiro_crew.dashboard.handlers import artifacts as artifact_routes
from kiro_crew.dashboard.handlers import themes
from kiro_crew.dashboard.handlers import worktree as wt
from kiro_crew.hooks import safe_read_file_bytes_with_identity, stat_identity
from kiro_crew.platform.defaults import DefaultPromptSourceProvider
from kiro_crew.security import paths


def _stall(path: Path) -> None:
    paths._mark_stalled(paths._stall_prefix(str(path)), 2.0)


def _fenced(*parts: str) -> Path:
    # The crew home is a per-test tmp dir here; ``diag`` is on its fence.
    d = Path(os.environ["KIROCREW_HOME"], "diag", *parts)
    d.mkdir(parents=True, exist_ok=True)
    return d


class TestProjectTree:
    @staticmethod
    async def _get(project: Path, **query: str) -> tuple[int, dict]:
        async with TestClient(TestServer(_make_app(str(project)))) as client:
            resp = await client.get("/api/project/tree", params={"path": str(project), **query})
            return resp.status, await resp.json()

    @pytest.mark.asyncio
    async def test_a_stall_cooldown_lists_a_healthy_project_and_folder(
        self, plain_project, mock_sel  # noqa: F811
    ):
        (plain_project / "sub").mkdir(parents=True)
        (plain_project / "sub" / "a.txt").write_text("x")
        _stall(plain_project)

        status, whole = await self._get(plain_project)
        assert status == 200, whole
        status, folder = await self._get(plain_project, dir="sub")
        assert status == 200, folder
        assert folder["paths"] == ["sub/a.txt"]

    @pytest.mark.asyncio
    async def test_a_fenced_folder_is_still_refused(self, mock_sel):  # noqa: F811
        # Real paths, so the folder is refused by the fence and not as a link.
        fenced = Path(os.path.realpath(_fenced()))
        status, data = await self._get(fenced.parent.parent, dir=f"{fenced.parent.name}/diag")
        assert status == 403
        assert data["code"] == "dir_refused"
        status, data = await self._get(fenced)
        assert status == 403
        assert data["code"] == "access_denied"


class TestPrompts:
    @staticmethod
    async def _entry(root: Path) -> dict | None:
        (root / "hello.md").write_text("# Hello\n")
        return await asyncio.to_thread(
            handlers._prompt_dir_entry, root / "hello.md", root.resolve(), "local"
        )

    @staticmethod
    async def _edition_sops(monkeypatch, home: Path, root: Path) -> list[str]:
        (root / "a.sop.md").write_text("# A\n")
        monkeypatch.setattr(DefaultPromptSourceProvider, "prompt_source_roots", lambda self: [root])
        # The scan also lists ~/.kiro/prompts; keep the real home's prompts out of it.
        monkeypatch.setattr(Path, "home", lambda: home)
        return [p["name"] for p in await asyncio.to_thread(handlers._build_prompt_base)]

    @pytest.mark.asyncio
    async def test_a_stall_cooldown_keeps_a_user_prompt(self, tmp_path):
        root = tmp_path / "prompts"
        root.mkdir()
        _stall(root)
        entry = await self._entry(root)
        assert entry is not None and entry["name"] == "hello"

    @pytest.mark.asyncio
    async def test_a_fenced_user_prompt_is_still_dropped(self):
        assert await self._entry(_fenced("prompts")) is None

    @pytest.mark.asyncio
    async def test_a_stall_cooldown_keeps_an_edition_sop(self, tmp_path, monkeypatch):
        root = tmp_path / "Pkg-1.0"
        root.mkdir()
        _stall(root)
        assert "a" in await self._edition_sops(monkeypatch, tmp_path, root)

    @pytest.mark.asyncio
    async def test_a_fenced_edition_sop_is_still_dropped(self, tmp_path, monkeypatch):
        assert "a" not in await self._edition_sops(monkeypatch, tmp_path, _fenced("Pkg-1.0"))


class TestThemeInstall:
    @staticmethod
    async def _install(source: Path) -> tuple[dict | None, str | None, int]:
        _make_theme(source)
        # _do_install runs on the discovery pool in the route; a worker thread here.
        return await asyncio.to_thread(themes._do_install, "local", {"path": str(source / "theme")})

    @pytest.mark.asyncio
    async def test_a_stall_cooldown_installs_from_a_healthy_folder(self, tmp_path):
        source = tmp_path / "packs"
        source.mkdir()
        _stall(source)
        theme, err, status = await self._install(source)
        assert err is None and theme is not None, (err, status)
        assert theme["slug"] == "lcars"

    @pytest.mark.asyncio
    async def test_a_fenced_folder_is_still_refused(self):
        theme, err, status = await self._install(Path(os.path.realpath(_fenced("packs"))))
        assert theme is None and status == 400
        assert err == "local path is not an allowed location"


@pytest.fixture
def config_home(tmp_path: Path):
    """The favourites and recents files live in tmp_path; the security log is a stub."""
    with (
        patch.object(chat_handlers, "config_dir", return_value=tmp_path / "config"),
        patch.object(chat_handlers, "sel", return_value=MagicMock()),
    ):
        (tmp_path / "config").mkdir()
        yield tmp_path / "config"


class TestProjectLists:
    @staticmethod
    def _store(home: Path, entries: list[str]) -> None:
        for name in ("favorite_projects.json", "recent_projects.json"):
            (home / name).write_text(json.dumps(entries), encoding="utf-8")

    @staticmethod
    async def _lists() -> tuple[list[str], list[str]]:
        favourites = await asyncio.to_thread(chat_handlers._read_favorite_projects)
        resp = await chat_handlers.api_recent_projects(
            make_mocked_request("GET", "/api/recent-projects")
        )
        return favourites, json.loads(resp.body)["dirs"]

    @pytest.mark.asyncio
    async def test_a_stall_cooldown_lists_a_healthy_favourite_and_recent(
        self, config_home, tmp_path
    ):
        (tmp_path / "proj").mkdir()
        proj = os.path.realpath(tmp_path / "proj")
        self._store(config_home, [proj])
        _stall(Path(proj))
        assert await self._lists() == ([proj], [proj])

    @pytest.mark.asyncio
    async def test_a_fenced_favourite_and_recent_stay_hidden(self, config_home):
        self._store(config_home, [os.path.realpath(_fenced("proj"))])
        assert await self._lists() == ([], [])

    @pytest.mark.asyncio
    async def test_an_entry_spelled_under_a_fenced_folder_stays_hidden_where_it_links(
        self, config_home, tmp_path
    ):
        (tmp_path / "proj").mkdir()
        link = Path(os.path.realpath(_fenced())) / "projx"
        make_dir_link(link, tmp_path / "proj")
        self._store(config_home, [str(link)])
        assert await self._lists() == ([], [])

    @pytest.mark.asyncio
    async def test_an_entry_that_links_into_a_fenced_folder_stays_hidden(
        self, config_home, tmp_path
    ):
        link = tmp_path / "in-link"
        make_dir_link(link, Path(os.path.realpath(_fenced("x"))))
        self._store(config_home, [str(link)])
        assert await self._lists() == ([], [])

    @pytest.mark.asyncio
    async def test_an_entry_whose_realpath_fails_keeps_the_bounded_gate(
        self, config_home, tmp_path, monkeypatch
    ):
        (tmp_path / "proj").mkdir()
        proj = os.path.realpath(tmp_path / "proj")
        self._store(config_home, [proj])

        def _fails(path, *args, **kwargs):
            raise OSError("the share dropped")

        asked: list[str] = []
        monkeypatch.setattr(os.path, "realpath", _fails)
        monkeypatch.setattr(chat_handlers, "is_sensitive_path", lambda p: asked.append(p))
        assert await asyncio.to_thread(chat_handlers._read_favorite_projects) == [proj]
        assert asked == [proj]


class TestGitTab:
    """The Git tab's repository list, the project's branch probe, its status and history."""

    @staticmethod
    async def _answers(project: Path) -> tuple[list[str], str, int, int]:
        roots = await asyncio.to_thread(
            git_repo_touches.resolve_repo_roots, [str(project / "a.txt")]
        )
        probe, _base, _info = await asyncio.to_thread(
            handlers.files._resolve_project_git, str(project)
        )
        async with TestClient(TestServer(_git_app(str(project)))) as client:
            status = await client.get("/api/project/git/status", params={"path": str(project)})
            log = await client.get("/api/project/git/log", params={"path": str(project)})
            return roots, probe, status.status, log.status

    @pytest.mark.asyncio
    async def test_a_stall_cooldown_keeps_a_healthy_repository(self, repo, mock_sel):  # noqa: F811
        _stall(repo)
        assert await self._answers(repo) == ([os.path.realpath(repo)], "ok", 200, 200)

    @pytest.mark.asyncio
    async def test_a_fenced_repository_is_still_refused(self, mock_sel):  # noqa: F811
        fenced = Path(os.path.realpath(_fenced("repo")))
        _git(fenced, "init", "-q", "-b", "trunk")
        assert await self._answers(fenced) == ([], "sensitive", 403, 403)

    @staticmethod
    async def _branch_label(project: Path) -> dict:
        # A cooldown over the home directory's own key: the bounded gate cannot resolve
        # its anchors then, so every path it judges reads as sensitive.
        _stall(project)
        _stall(Path.home())
        return (await asyncio.to_thread(handlers.files._resolve_project_git, str(project)))[2]

    @pytest.mark.asyncio
    async def test_a_home_key_cooldown_keeps_the_branch_label(self, repo, tmp_path):  # noqa: F811
        # A linked worktree's label takes both reads: its `.git` pointer file, then HEAD.
        worktree = tmp_path / "wt"
        _git(repo, "worktree", "add", "-q", "-b", "feat/x", str(worktree))
        assert (await self._branch_label(repo)).get("branch") == "trunk"
        assert (await self._branch_label(worktree)).get("branch") == "feat/x"

    @pytest.mark.asyncio
    async def test_a_head_in_a_fenced_folder_is_still_not_read(self, tmp_path):
        gitdir = _fenced("gitdir")
        (gitdir / "HEAD").write_text("ref: refs/heads/trunk\n")
        project = tmp_path / "linked"
        project.mkdir()
        (project / ".git").write_text(f"gitdir: {gitdir}\n")
        info = await self._branch_label(project)
        assert info.get("repo") is True and "branch" not in info, info


class TestWorktreeCreate:
    """The follow-up card's separate copy: ``POST /api/worktree/create``."""

    @pytest.fixture(autouse=True)
    def _plain_git(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(wt, "sel", lambda: MagicMock())
        _floor_monkeypatch.setattr(
            wt, "sandboxed_spawn_argv", lambda argv, mode="standard", **kw: (list(argv), {}, None)
        )

    @staticmethod
    async def _create(project: Path) -> tuple[int, dict]:
        async with TestClient(TestServer(_worktree_app(str(project)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(project), "branch": "feat/x"}
            )
            return resp.status, await resp.json()

    @pytest.mark.asyncio
    async def test_a_stall_cooldown_creates_a_healthy_worktree(self, repo):  # noqa: F811
        _stall(repo)
        status, body = await self._create(repo)
        assert (status, body.get("reused")) == (200, False), body
        assert os.path.isdir(body["path"])

    @pytest.mark.asyncio
    async def test_a_fenced_repository_is_still_refused(self):
        fenced = Path(os.path.realpath(_fenced("repo")))
        _git(fenced, "init", "-q", "-b", "trunk")
        assert await self._create(fenced) == (403, {"error": "Access denied"})

    @pytest.mark.asyncio
    async def test_a_link_at_the_new_copys_name_keeps_the_bounded_gate(
        self, repo, tmp_path  # noqa: F811
    ):
        make_dir_link(tmp_path / "proj-wt-x", Path(os.path.realpath(_fenced("x"))))
        assert await self._create(repo) == (403, {"error": "Access denied"})

    def test_a_new_copy_whose_realpath_fails_keeps_the_bounded_gate(self, tmp_path, monkeypatch):
        def _fails(path, *args, **kwargs):
            raise OSError("the share dropped")

        asked: list[str] = []
        monkeypatch.setattr(os.path, "realpath", _fails)
        monkeypatch.setattr(wt, "is_sensitive_path", lambda p: asked.append(p) or True)
        root = str(tmp_path / "proj")
        assert wt._create_worktree_sync(root, "feat/x") == ({"error": "Access denied"}, 403)
        assert asked == [root + "-wt-x"]


class TestChatDocumentSave:
    """Saving a chat's document to Artifacts: ``POST /api/artifacts/materialize``."""

    @pytest.fixture(autouse=True)
    def store(self, tmp_path, _floor_monkeypatch) -> ArtifactStore:
        store = ArtifactStore(root=tmp_path / "artifacts")
        _floor_monkeypatch.setattr(art_mod, "_default_store", store)
        _floor_monkeypatch.setattr(
            artifact_routes, "_is_restricted_session", lambda state, req: False
        )
        _floor_monkeypatch.setattr(artifact_routes, "_audit", lambda **kw: None)
        return store

    @staticmethod
    async def _save(path: Path, recorded: Path) -> tuple[int, dict]:
        recorded.write_text("# notes\n", encoding="utf-8", newline="\n")
        log = _ChatLog(
            sessions=[{"key": "chat-1", "title": "T", "modified": 1.0}],
            messages={"chat-1": [_doc_change(str(path))]},
        )
        resp = await artifact_routes.api_artifact_materialize(
            _artifact_request(body={"path": str(path)}, conversation_log=log)
        )
        return resp.status, json.loads(resp.body)

    @pytest.mark.asyncio
    # A cooldown over the folder's prefix reaches the save's own check of the document; one
    # over the home directory's key reaches the identity and read checks too.
    @pytest.mark.parametrize("home_key", [False, True], ids=["document-folder", "home-key"])
    async def test_a_stall_cooldown_saves_a_healthy_document(self, store, tmp_path, home_key):
        doc = tmp_path / "docs" / "notes.md"
        doc.parent.mkdir()
        _stall(doc.parent)
        if home_key:
            _stall(Path.home())
        status, body = await self._save(doc, doc)
        assert status == 200, body
        # Off the loop, as the dashboard reads the store.
        saved = await asyncio.to_thread(store.get, body["slug"])
        assert saved.content == "# notes\n"

    @pytest.mark.asyncio
    async def test_a_fenced_document_is_still_refused(self):
        doc = Path(os.path.realpath(_fenced("docs"))) / "notes.md"
        _stall(doc.parent)
        assert await self._save(doc, doc) == (
            400,
            {"error": "path is not a document from your chat history"},
        )

    @requires_symlinks
    @pytest.mark.asyncio
    async def test_a_recorded_link_to_a_fenced_document_is_still_refused(self, tmp_path):
        fenced = Path(os.path.realpath(_fenced("docs"))) / "notes.md"
        link = tmp_path / "notes.md"
        link.symlink_to(fenced)
        _stall(tmp_path)
        assert await self._save(link, fenced) == (
            400,
            {"error": "path is not a document from your chat history"},
        )

    @requires_symlinks
    @pytest.mark.asyncio
    async def test_a_name_whose_expansion_links_into_a_fence_is_still_refused(
        self, tmp_path, monkeypatch
    ):
        # The bounded gate reads ``$KC_DOC`` through its expansion; that name links into the
        # fence, so the bounded gate refuses the literal file, at the save's own check and
        # for the recorded documents' identities.
        fenced = Path(os.path.realpath(_fenced("docs"))) / "notes.md"
        fenced.write_text("# fenced\n", encoding="utf-8", newline="\n")
        monkeypatch.setenv("KC_DOC", "linked")
        (tmp_path / "r-linked.md").symlink_to(fenced)
        literal = tmp_path / "r-$KC_DOC.md"
        assert await self._save(literal, literal) == (
            400,
            {"error": "path is not a document from your chat history"},
        )
        assert await asyncio.to_thread(stat_identity, str(literal), canonical_gate=True) is None

    @requires_symlinks
    @pytest.mark.asyncio
    async def test_a_posted_spelling_through_a_link_loop_is_refused_before_the_read(self, tmp_path):
        # The save's own check keeps the bounded gate for ``loop/../d/notes.md``, whose
        # non-strict realpath still holds ``d``, a link into the fence: refused by the bounded
        # gate there, not left to the read with another document's identity allowed.
        fenced = Path(os.path.realpath(_fenced("docs")))
        (fenced / "notes.md").write_text("# fenced\n", encoding="utf-8", newline="\n")
        (tmp_path / "loop").symlink_to("loop")
        (tmp_path / "d").symlink_to(fenced, target_is_directory=True)
        spelled = tmp_path / "loop" / ".." / "d" / "notes.md"
        healthy = tmp_path / "other.md"
        healthy.write_text("# other\n", encoding="utf-8", newline="\n")
        log = _ChatLog(
            sessions=[{"key": "chat-1", "title": "T", "modified": 1.0}],
            messages={"chat-1": [_doc_change(str(spelled)), _doc_change(str(healthy))]},
        )
        resp = await artifact_routes.api_artifact_materialize(
            _artifact_request(body={"path": str(spelled)}, conversation_log=log)
        )
        assert (resp.status, json.loads(resp.body)) == (
            400,
            {"error": "path is not a document from your chat history"},
        )

    @requires_symlinks
    @pytest.mark.asyncio
    async def test_a_recorded_spelling_through_a_link_loop_keeps_the_bounded_gate(self, tmp_path):
        # A strict realpath of ``loop/..`` does not complete; the non-strict one comes back as
        # ``d/notes.md`` with ``d``, a link into the fence, never followed. The allowlist of
        # recorded documents must not take that file's identity.
        fenced = Path(os.path.realpath(_fenced("docs")))
        (fenced / "notes.md").write_text("# fenced\n", encoding="utf-8", newline="\n")
        (tmp_path / "loop").symlink_to("loop")
        (tmp_path / "d").symlink_to(fenced, target_is_directory=True)
        spelled = str(tmp_path / "loop" / ".." / "d" / "notes.md")
        assert await asyncio.to_thread(stat_identity, spelled, canonical_gate=True) is None
        # Nor does the read take it, even with that file's identity allowed.
        st = os.stat(fenced / "notes.md")
        allowed = {(st.st_dev, st.st_ino)}
        read = safe_read_file_bytes_with_identity
        assert await asyncio.to_thread(read, spelled, allowed, canonical_gate=True) is None
