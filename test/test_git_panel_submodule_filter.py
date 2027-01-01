"""The Git panel's filter-driver refusal holds for a submodule's own config too.

``git status`` in a repository starts a child git in each initialized submodule,
and that child reads the submodule's OWN config, so a ``filter.<name>.clean`` that
only a submodule declares runs on the status poll exactly like the top
repository's would. The status, log and branch-diff routes refuse it the way they
refuse the top repository's, and only for the keys that rule names.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.dashboard.handlers import (
    api_project_git_branch_diff,
    api_project_git_log,
    api_project_git_status,
)
from kiro_crew.dashboard.handlers import files as files_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_CREDENTIAL_KEY = "credential.https://example.invalid.helper"


class _Slot:
    def __init__(self, project: str) -> None:
        self.project = project


class _State:
    def __init__(self, *projects: str) -> None:
        self._slots = {f"s{i}": _Slot(p) for i, p in enumerate(projects)}


def _make_app(project: str) -> web.Application:
    app = web.Application()
    app["state"] = _State(project)
    app.router.add_get("/api/project/git/status", api_project_git_status)
    app.router.add_get("/api/project/git/log", api_project_git_log)
    app.router.add_get("/api/project/git/branch-diff", api_project_git_branch_diff)
    return as_owner(app)


@pytest.fixture(autouse=True)
def passthrough_sandbox(_floor_monkeypatch):
    """Run Git unwrapped; production answers 503 when no sandbox backend exists."""
    _floor_monkeypatch.setattr(
        files_mod,
        "sandboxed_spawn_argv",
        lambda argv, mode="standard", **kw: (list(argv), dict(kw.get("env") or os.environ), None),
    )


@pytest.fixture(autouse=True)
def mock_sel():
    with patch("kiro_crew.dashboard.handlers.sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


def _git(cwd: Path, *args: str) -> None:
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
    subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _superproject(
    tmp_path: Path, *sub_config: tuple[str, str], name: str = "x"
) -> tuple[Path, Path]:
    """``sup`` on ``feature`` (cut from ``main``) holding one initialized submodule ``sub``.

    *sub_config* is written, in order, to the submodule's own ``.git/config`` after
    every commit, and the submodule's file is left with a stale mtime so the next
    status re-reads it through whatever ``filter=<name>`` names. Returns the
    superproject and the marker path a ``filter.<name>.clean`` from
    :func:`_marker_filter` creates.
    """
    sup = tmp_path / "sup"
    sub = sup / "sub"
    sub.mkdir(parents=True)
    _git(sup, "init", "-q", "-b", "main")
    _git(sub, "init", "-q", "-b", "main")
    (sub / "cat").write_text("hi\n")
    (sub / ".gitattributes").write_text(f"* filter={name}\n")
    _git(sub, "add", "cat", ".gitattributes")
    _git(sub, "commit", "-qm", "s")
    (sup / "readme").write_text("r\n")
    (sup / "dir").mkdir()
    (sup / "dir" / "f").write_text("d\n")
    _git(sup, "add", "sub", "readme", "dir")
    _git(sup, "commit", "-qm", "i")
    _git(sup, "switch", "-qc", "feature")
    (sup / "readme").write_text("r\nx\n")
    _git(sup, "commit", "-qam", "f")
    for key, value in sub_config:
        _git(sub, "config", key, value)
    os.utime(sub / "cat", (1, 1))
    return sup, tmp_path / "RAN"


def _marker_filter(marker: Path, name: str = "x") -> tuple[str, str]:
    return (f"filter.{name}.clean", f"sh -c 'touch {marker.as_posix()}; cat'")


async def _get(route: str, project: Path) -> tuple[int, dict]:
    async with TestClient(TestServer(_make_app(str(project)))) as client:
        resp = await client.get(f"/api/project/git/{route}", params={"path": str(project)})
        return resp.status, await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "credential_first", [False, True], ids=["filter-only", "credential-helper-listed-first"]
)
async def test_status_refuses_a_submodule_that_declares_a_clean_filter(
    tmp_path: Path, credential_first: bool
) -> None:
    config = [_marker_filter(tmp_path / "RAN")]
    if credential_first:
        # A key the status rule does not name, listed BEFORE the filter key, must
        # not hide it.
        config.insert(0, (_CREDENTIAL_KEY, "store"))
    sup, marker = _superproject(tmp_path, *config)

    status, body = await _get("status", sup)

    assert (status, body.get("code"), body.get("cause")) == (
        503,
        "git_status_filter_refused",
        "declared",
    )
    assert not marker.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["submodule", "top-level"])
async def test_an_empty_named_filter_driver_is_refused_too(tmp_path: Path, where: str) -> None:
    """Git binds an empty ``filter=`` attribute to ``[filter ""]``, key ``filter..clean``."""
    driver = _marker_filter(tmp_path / "RAN", name="")
    if where == "submodule":
        sup, marker = _superproject(tmp_path, driver, name="")
    else:
        sup, marker = _superproject(tmp_path)
        (sup / ".gitattributes").write_text("* filter=\n")
        _git(sup, "add", ".gitattributes")
        _git(sup, "commit", "-qm", "a")
        _git(sup, "config", *driver)
        os.utime(sup / "readme", (1, 1))

    status, body = await _get("status", sup)

    assert (status, body.get("code"), body.get("cause")) == (
        503,
        "git_status_filter_refused",
        "declared",
    )
    assert not marker.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["log", "branch-diff"])
async def test_log_and_branch_diff_refuse_the_same_submodule(tmp_path: Path, route: str) -> None:
    sup, marker = _superproject(tmp_path, _marker_filter(tmp_path / "RAN"))

    status, body = await _get(route, sup)

    code = {"log": "git_log_filter_refused", "branch-diff": "git_branch_diff_filter_refused"}
    assert (status, body.get("code"), body.get("cause")) == (503, code[route], "declared")
    assert not marker.exists()


@pytest.mark.asyncio
async def test_a_project_folder_below_the_root_is_refused_for_a_submodule_beside_it(
    tmp_path: Path,
) -> None:
    """Status from a subfolder still checks every submodule of the repository."""
    sup, marker = _superproject(tmp_path, _marker_filter(tmp_path / "RAN"))

    status, body = await _get("status", sup / "dir")

    assert (status, body.get("code"), body.get("cause")) == (
        503,
        "git_status_filter_refused",
        "declared",
    )
    assert not marker.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sub_config", [(), ((_CREDENTIAL_KEY, "store"),)], ids=["clean", "credential-helper-only"]
)
async def test_status_still_lists_a_submodule_with_no_filter_driver(
    tmp_path: Path, sub_config: tuple[tuple[str, str], ...]
) -> None:
    sup, _marker = _superproject(tmp_path, *sub_config)
    (sup / "readme").write_text("changed\n")

    status, body = await _get("status", sup)

    assert status == 200
    assert {"path": "readme", "status": "M", "staged": False} in [
        {k: f[k] for k in ("path", "status", "staged")} for f in body["files"]
    ]


@pytest.mark.asyncio
async def test_an_unreadable_submodule_config_refuses_as_unreadable(tmp_path: Path) -> None:
    sup, _marker = _superproject(tmp_path)
    with open(sup / "sub" / ".git" / "config", "a", encoding="utf-8") as config:
        config.write("[broken\n")

    status, body = await _get("status", sup)

    assert (status, body.get("code"), body.get("cause")) == (
        503,
        "git_status_filter_refused",
        "unreadable",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("past_cap", [True, False], ids=["past-the-cap", "under-the-cap"])
async def test_nested_config_listings_past_the_panel_cap_refuse_as_unreadable(
    tmp_path: Path, monkeypatch, past_cap: bool
) -> None:
    """The walk's config listings share the panel's output cap, cut at it, not buffered whole.

    The listing is sized past the real cap: ``_run_git_bounded`` takes the cap as a
    parameter default, so the facade's cap is not a name a test may rebind."""
    cap = files_mod._GIT_PANEL_STDOUT_CAP
    # Each ``big.kNNNNNNNN`` name lists as 14 bytes (``-z``), so this many keys pass the cap.
    keys = cap // 14 + 1000 if past_cap else 20000
    sup, _marker = _superproject(tmp_path)
    with open(sup / "sub" / ".git" / "config", "a", encoding="utf-8") as config:
        config.write("[big]\n" + "".join(f"\tk{i:08d} = v\n" for i in range(keys)))
    (sup / "readme").write_text("changed\n")
    listed: list[tuple[int, int]] = []
    real_run = files_mod._run_git_bounded

    def _spy(args: list[str], *rest, **kwargs):
        rc, text, truncated = real_run(args, *rest, **kwargs)
        if "cap" in kwargs and args[1:2] == ["config"]:
            listed.append((kwargs["cap"], len(text.encode("utf-8", "surrogateescape"))))
        return rc, text, truncated

    monkeypatch.setattr(files_mod, "_run_git_bounded", _spy)

    status, body = await _get("status", sup)

    if past_cap:
        assert (status, body.get("code"), body.get("cause")) == (
            503,
            "git_status_filter_refused",
            "unreadable",
        )
        assert listed and sum(size for _, size in listed) <= cap
        # The last listing stopped at the budget left, not at the probe timeout.
        assert listed[-1][1] == listed[-1][0]
    else:
        assert (status, body["repo"]) == (200, True)
        assert {"path": "readme", "status": "M", "staged": False} in [
            {k: f[k] for k in ("path", "status", "staged")} for f in body["files"]
        ]


@pytest.mark.parametrize("mode", ["160000", "100644"], ids=["gitlinks", "files"])
def test_an_index_listing_counts_only_its_gitlinks_against_the_cap(
    tmp_path: Path, monkeypatch, mode: str
) -> None:
    """Past the panel's cap in gitlinks the walk is unreadable; in files it is a big repo."""
    cap = files_mod._GIT_PANEL_STDOUT_CAP
    sup, _marker = _superproject(tmp_path)
    folder = "/".join(["d" * 200] * 15)
    entries = cap // 3000 + 50
    subprocess.run(
        ["git", "update-index", "--index-info"],
        cwd=str(sup),
        input="".join(f"{mode} {'1' * 40}\t{folder}/{i:08d}\n" for i in range(entries)).encode(),
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    kept: list[int] = []
    real_run = files_mod._run_git_bounded

    def _spy(args: list[str], *rest, **kwargs):
        rc, text, truncated = real_run(args, *rest, **kwargs)
        if args[1:2] == ["ls-files"]:
            kept.append(len(text))
        return rc, text, truncated

    monkeypatch.setattr(files_mod, "_run_git_bounded", _spy)

    cause = files_mod._repo_filter_refusal_cause(["git"], str(sup), dict(os.environ))

    if mode == "160000":
        # Cut at the budget left, never read whole.
        assert cause == "unreadable" and cap - 1000 < kept[0] <= cap
    else:
        # The one real gitlink, ``sub``, and then its own listing, which has none.
        assert cause == "" and kept == [len(f"160000 {'1' * 40} 0\tsub\0"), 0]


@pytest.mark.asyncio
@pytest.mark.parametrize("declares_filter", [False, True], ids=["clean", "filter"])
async def test_a_repository_trusted_through_safe_directory_is_walked_as_before(
    tmp_path: Path, monkeypatch, declares_filter: bool
) -> None:
    """The walk keeps the caller's own ``GIT_CONFIG_*`` entries ahead of its pins."""
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "safe.directory")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "*")
    config = [_marker_filter(tmp_path / "RAN")] if declares_filter else []
    sup, marker = _superproject(tmp_path, *config)

    status, body = await _get("status", sup)

    if declares_filter:
        assert (status, body.get("code"), body.get("cause")) == (
            503,
            "git_status_filter_refused",
            "declared",
        )
    else:
        assert (status, body["repo"]) == (200, True)
    assert not marker.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("declares_filter", [False, True], ids=["clean", "filter"])
async def test_a_submodule_safe_directory_does_not_name_is_read_as_status_reads_it(
    tmp_path: Path, monkeypatch, declares_filter: bool
) -> None:
    """Only the superproject is trusted; status's child git opens the submodule anyway."""
    config = [_marker_filter(tmp_path / "RAN")] if declares_filter else []
    sup, marker = _superproject(tmp_path, *config)
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "safe.directory")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", os.path.realpath(sup))

    status, body = await _get("status", sup)

    if declares_filter:
        assert (status, body.get("code"), body.get("cause")) == (
            503,
            "git_status_filter_refused",
            "declared",
        )
    else:
        assert (status, body.get("repo")) == (200, True)
    assert not marker.exists()


def test_a_config_count_git_refuses_reads_nothing(tmp_path: Path) -> None:
    from kiro_crew.platform import update_governance

    assert (
        update_governance.nested_repo_config_keys(str(tmp_path), env={"GIT_CONFIG_COUNT": "x"})
        is None
    )


@pytest.mark.asyncio
async def test_a_bare_repository_still_lists_its_log(tmp_path: Path) -> None:
    """No work tree: no status runs there, so no nested repository can be visited."""
    sup, _marker = _superproject(tmp_path)
    bare = tmp_path / "bare.git"
    _git(tmp_path, "clone", "-q", "--bare", str(sup), str(bare))

    status, body = await _get("log", bare)

    assert (status, body["repo"]) == (200, True)
    assert len(body["commits"]) == 2


@pytest.mark.asyncio
async def test_an_inherited_literal_pathspecs_setting_still_finds_the_submodule(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("GIT_LITERAL_PATHSPECS", "1")
    sup, marker = _superproject(tmp_path, _marker_filter(tmp_path / "RAN"))

    status, body = await _get("status", sup / "dir")

    assert (status, body.get("code"), body.get("cause")) == (
        503,
        "git_status_filter_refused",
        "declared",
    )
    assert not marker.exists()


def test_a_folder_outside_a_redirected_work_tree_is_not_read_as_bare(tmp_path: Path) -> None:
    """``core.worktree`` puts the project folder outside the work tree; status still runs."""
    from kiro_crew.platform import update_governance

    sup, _marker = _superproject(tmp_path)
    with open(sup / "sub" / ".git" / "config", "a", encoding="utf-8") as config:
        config.write("[broken\n")
    gitdir_home = tmp_path / "gd"
    gitdir_home.mkdir()
    rename_with_retry(sup / ".git", gitdir_home / ".git")
    _git(gitdir_home, "config", "core.worktree", str(sup))

    assert update_governance.nested_repo_config_keys(str(gitdir_home)) is None
    bare = tmp_path / "bare.git"
    _git(tmp_path, "clone", "-q", "--bare", str(gitdir_home), str(bare))
    assert update_governance.nested_repo_config_keys(str(bare)) == []
