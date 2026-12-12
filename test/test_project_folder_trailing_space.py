"""A picked project folder keeps its name exactly, a trailing space included.

On POSIX a folder name can end in a space, so ``"/work/proj "`` and ``"/work/proj"`` are two
folders. The picker sends the folder a person picked, and every route that stores or reads a
chat's project must keep that string as it is: trimmed, the chat would bind to the sibling
without the space, or be refused when no sibling exists. Text that is only whitespace still
names no folder.
"""

from __future__ import annotations

import asyncio
import json
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows drops a trailing space from a folder name"
)

KEY = "chat-1-spaced"


def _restore(home):
    state = _make_state(home / "sessions")
    state.sessions.aprepare_cwd_clear = AsyncMock()
    state.sessions.retract_cwd = MagicMock()
    asyncio.run(cp.restore_open_slots_async(state))
    return state, state._slots[KEY]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An open idle chat, plus ``proj `` (trailing space) beside its sibling ``proj``."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj ").mkdir()
    (tmp_path / "lonely ").mkdir()
    seed = _make_state(tmp_path / "sessions")
    history_key = _history_key_for(KEY)
    seed.conversation_log.append(history_key, "user", "question")
    seed.conversation_log.append(history_key, "assistant", "answer")
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": [KEY], "ts": 0.0}), encoding="utf-8"
    )
    return tmp_path


async def _pick(state, project: str):
    from kiro_crew.dashboard.chat import api_chat_slot_project

    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/project", api_chat_slot_project)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(f"/api/chat/slots/{KEY}/project", json={"project": project})
        return resp.status, await resp.json()


def _pick_flush_restart(home, project: str) -> tuple[int, dict, str, str]:
    state, slot = _restore(home)
    status, body = asyncio.run(_pick(state, project))
    picked = slot.project
    state._flush_dirty_slots()
    _, restored = _restore(home)
    return status, body, picked, restored.project


@pytest.mark.parametrize("name", ["proj ", "lonely "], ids=["beside-sibling", "no-sibling"])
def test_set_project_binds_a_folder_ending_in_a_space_and_it_survives_a_restart(home, name):
    from kiro_crew.dashboard.session_directive_apply import _set_project

    spaced = str(home / name)
    state, slot = _restore(home)
    result = asyncio.run(_set_project(state, slot, {"project": spaced}))
    state._flush_dirty_slots()
    _, restored = _restore(home)

    assert not result.startswith("Error"), result
    assert (slot.project, restored.project) == (spaced, spaced)


def test_set_project_of_only_whitespace_clears_the_project(home):
    from kiro_crew.dashboard.session_directive_apply import _set_project

    state, slot = _restore(home)
    slot.project = str(home / "proj")
    result = asyncio.run(_set_project(state, slot, {"project": "   "}))

    assert (result.startswith("Project cleared"), slot.project) == (True, "")


@pytest.mark.parametrize("name", ["proj ", "lonely "], ids=["beside-sibling", "no-sibling"])
def test_a_picked_folder_ending_in_a_space_is_bound_and_survives_a_restart(home, name):
    spaced = str(home / name)

    status, body, picked, restored = _pick_flush_restart(home, spaced)

    assert status == 200, body
    assert (body["project"], picked, restored) == (spaced, spaced, spaced), (
        "the pick dropped the folder's trailing space and bound another folder "
        f"(or none): response={body.get('project')!r} slot={picked!r} restart={restored!r}"
    )


def test_a_pick_of_only_whitespace_clears_the_project(home):
    status, body, picked, restored = _pick_flush_restart(home, "   ")

    assert status == 200, body
    assert (picked, restored) == ("", "")


def test_a_pick_with_a_leading_space_names_no_folder(home):
    """A leading space is not part of an absolute path, so it is not quietly dropped."""
    state, slot = _restore(home)

    status, _body = asyncio.run(_pick(state, " " + str(home / "proj")))

    assert (status, slot.project) == (400, "")


@pytest.mark.parametrize("name", ["proj ", "lonely "], ids=["beside-sibling", "no-sibling"])
def test_a_new_chat_born_in_a_folder_ending_in_a_space_keeps_it(home, name):
    from kiro_crew.dashboard.chat_api.slot_birth_project import _resolved_birth_project

    project, refusal = asyncio.run(_resolved_birth_project(str(home / name), caller="test"))

    assert (project, refusal) == (str(home / name), None)


def test_a_new_chat_born_in_only_whitespace_is_refused(home):
    from kiro_crew.dashboard.chat_api.slot_birth_project import _resolved_birth_project

    project, refusal = asyncio.run(_resolved_birth_project("   ", caller="test"))

    assert project == ""
    assert refusal is not None and refusal[1]["code"] == "not_a_directory"


async def _worktree_create(home, monkeypatch, project: str, repo: str) -> tuple[int, list[str]]:
    """POST /api/worktree/create from a chat bound to *project*; the folders git was asked about."""
    from kiro_crew.dashboard.handlers import worktree as wt_mod

    probed: list[str] = []

    def probe(repo_root: str) -> tuple[None, str]:
        probed.append(repo_root)
        return None, "fatal: not a git repository (or any of the parent directories): .git\n"

    monkeypatch.setattr(wt_mod, "_toplevel_probe", probe)

    @web.middleware
    async def owner(request, handler):
        request["app"] = ""
        request["user"] = "owner"
        return await handler(request)

    state = MagicMock()
    state.owner_id = "owner"
    state._slots = {KEY: MagicMock(project=project)}
    app = web.Application(middlewares=[owner])
    app["state"] = state
    app.router.add_post("/api/worktree/create", wt_mod.api_worktree_create)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/worktree/create", json={"repo": repo, "branch": "feat/x"})
        return resp.status, probed


@pytest.mark.parametrize("name", ["proj ", "lonely "], ids=["beside-sibling", "no-sibling"])
def test_a_worktree_is_made_from_the_spaced_folder_the_chat_is_bound_to(home, monkeypatch, name):
    spaced = str(home / name)

    status, probed = asyncio.run(_worktree_create(home, monkeypatch, spaced, spaced))

    assert probed == [spaced], f"status={status}: git was pointed at {probed!r}, not {spaced!r}"


def test_gits_toplevel_answer_keeps_the_folders_trailing_space(home, monkeypatch):
    import subprocess

    from kiro_crew.dashboard.handlers import worktree as wt_mod

    spaced = str(home / "proj ")

    def run_git(argv, cwd, **_kw):
        return subprocess.CompletedProcess(argv, 0, stdout=spaced + "\n", stderr="")

    monkeypatch.setattr(wt_mod, "_run_git", run_git)

    assert wt_mod._toplevel_probe(spaced) == (spaced, "")


def test_a_worktree_for_a_repo_of_only_whitespace_is_refused(home, monkeypatch):
    status, probed = asyncio.run(_worktree_create(home, monkeypatch, str(home / "proj"), "   "))

    assert (status, probed) == (400, [])


@pytest.fixture
def trust(home):
    from kiro_crew import skill_trust

    if not skill_trust.project_skill_traversal_supported():
        pytest.skip("project skills require no-follow directory-descriptor traversal")
    skill_trust.reset_cache_for_tests()
    for name in ("proj", "proj "):
        (home / name / ".kiro" / "skills").mkdir(parents=True)
    yield skill_trust
    skill_trust.reset_cache_for_tests()


def test_a_trusted_sibling_does_not_cover_the_folder_ending_in_a_space(home, trust):
    trust.grant_project_trust(str(home / "proj"))

    assert trust.canonical_key(str(home / "proj ")) == str(home / "proj ")
    assert trust.is_project_trusted(str(home / "proj ")) is False


def test_a_grant_and_revoke_on_the_folder_ending_in_a_space_leave_its_sibling_alone(home, trust):
    trust.grant_project_trust(str(home / "proj "))
    assert trust.is_project_trusted(str(home / "proj")) is False

    trust.grant_project_trust(str(home / "proj"))
    assert trust.revoke_project_trust(str(home / "proj ")) is True
    assert (
        trust.is_project_trusted(str(home / "proj ")),
        trust.is_project_trusted(str(home / "proj")),
    ) == (False, True)


def test_revoking_the_folder_ending_in_a_space_from_settings_keeps_its_siblings_grant(
    home, trust, monkeypatch
):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from kiro_crew.dashboard.handlers import prompts

    monkeypatch.setattr(
        trust, "sel", lambda: SimpleNamespace(log_governance_decision=Mock()), raising=False
    )
    monkeypatch.setattr(prompts, "is_owner_dashboard_request", lambda _r: True, raising=False)
    trust.grant_project_trust(str(home / "proj"))
    trust.grant_project_trust(str(home / "proj "))
    request = SimpleNamespace(
        app={"state": object()},
        headers={"X-Session-Key": "dashboard:chat-7"},
        query={"path": str(home / "proj ")},
    )

    response = asyncio.run(prompts.api_skills_trust_revoke(request))

    assert response.status == 200, response.body
    assert (
        trust.is_project_trusted(str(home / "proj ")),
        trust.is_project_trusted(str(home / "proj")),
    ) == (False, True)


async def _favorite(home, method: str, path: str) -> tuple[int, dict]:
    from unittest.mock import patch

    from kiro_crew.dashboard import chat_handlers as ch

    @web.middleware
    async def owner(request, handler):
        request["app"] = ""
        request["user"] = "owner"
        return await handler(request)

    state = MagicMock()
    state.owner_id = "owner"
    app = web.Application(middlewares=[owner])
    app["state"] = state
    app.router.add_post("/api/favorite-projects", ch.api_favorite_project_add)
    app.router.add_delete("/api/favorite-projects", ch.api_favorite_project_remove)
    with patch("kiro_crew.dashboard.chat_handlers.config_dir", return_value=home):
        async with TestClient(TestServer(app)) as client:
            if method == "add":
                resp = await client.post("/api/favorite-projects", json={"path": path})
            else:
                resp = await client.delete("/api/favorite-projects", params={"path": path})
            return resp.status, await resp.json()


def test_a_folder_ending_in_a_space_is_favourited_and_unfavourited_itself(home):
    spaced, sibling = str(home / "proj "), str(home / "proj")
    asyncio.run(_favorite(home, "add", sibling))

    status, body = asyncio.run(_favorite(home, "add", spaced))
    assert (status, body["dirs"]) == (200, [sibling, spaced])

    status, body = asyncio.run(_favorite(home, "remove", spaced))
    assert (status, body["dirs"]) == (200, [sibling])


@pytest.mark.parametrize("method", ["add", "remove"])
def test_a_favourite_of_only_whitespace_is_refused(home, method):
    status, body = asyncio.run(_favorite(home, method, "   "))

    assert (status, body.get("code")) == (400, "path_required")


@pytest.mark.parametrize(
    ("printed", "path"),
    [
        ("/w/proj \n", "/w/proj "),
        ("/w/proj\n", "/w/proj"),
        (" /w/proj\n", " /w/proj"),
        ("/w/proj ", "/w/proj "),
        ("\n", ""),
    ],
)
def test_git_path_output_removes_only_gits_line_terminator(printed, path):
    from kiro_crew.git_worktree_scope import git_path_output

    assert git_path_output(printed) == path


def test_a_posix_cr_before_gits_terminator_is_part_of_the_path():
    from kiro_crew.git_worktree_scope import git_path_output

    assert git_path_output("/w/proj\r\n") == "/w/proj\r"


def _git_env() -> dict[str, str]:
    import os

    from git_maintenance_helpers import git_maintenance_off_entries

    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    env.update(git_maintenance_off_entries(env))
    return env


def test_the_git_panel_reports_the_spaced_repo_as_its_root(home, monkeypatch):
    import os
    import subprocess

    from kiro_crew.dashboard.handlers import api_project_git_status
    from kiro_crew.dashboard.handlers import files as files_mod

    monkeypatch.setattr(
        files_mod,
        "sandboxed_spawn_argv",
        lambda argv, mode="standard", **kw: (list(argv), dict(kw.get("env") or os.environ), None),
    )
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(home))
    for name in ("proj", "proj "):
        subprocess.run(
            ["git", "init", "-q", "-b", "trunk"],
            cwd=home / name,
            check=True,
            capture_output=True,
            env=_git_env(),
            timeout=FALLBACK_TIMEOUT_SECS,
        )
    spaced = os.path.realpath(home / "proj ")
    state = MagicMock()
    state._slots = {KEY: MagicMock(project=spaced)}

    async def status() -> dict:
        app = web.Application()
        app["state"] = state
        app.router.add_get("/api/project/git/status", api_project_git_status)
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/project/git/status", params={"path": spaced})
            assert resp.status == 200, await resp.text()
            return await resp.json()

    monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", MagicMock())
    data = asyncio.run(status())

    assert data["repoRoot"] == spaced
