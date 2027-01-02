"""jj workspaces in the file API: the finder, the guarded runner, and the project chip label.

A workspace is repository content, so most of this file pins what a jj spawn may and
may not do: where jj is found, what the repository can make it load, what it may
write, and that every failure leaves the answer git gave. ``GET /api/project/git``
is the first consumer.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from git_maintenance_helpers import git_maintenance_off_entries

import kiro_crew.dashboard.handlers.files as files_mod
from kiro_crew import sandbox
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.dashboard.handlers import api_project_git
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

_POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="the stub jj is a POSIX shell script")


def _native(found: str | None, name: str) -> str | None:
    """The binary *found* resolves to, or ``None`` when it is not *name* itself.

    A version-manager shim is a script, or a link to the manager's own binary, and it
    picks the tool from ``HOME`` and ``$XDG_CONFIG_HOME``, which the real-jj tests
    replace (testing-conventions: a shimmed tool resolves before ``HOME`` changes).
    """
    if found is None:
        return None
    real = os.path.realpath(found)
    try:
        with open(real, "rb") as binary:
            script = binary.read(2) == b"#!"
    except OSError:
        return None
    return None if script or os.path.basename(real) != name else real


# Resolved once, at collection, under the operator's HOME and PATH, before a test changes them.
_FOUND_JJ = shutil.which("jj")
_REAL_JJ = _native(_FOUND_JJ, "jj")
_REAL_GIT = _native(shutil.which("git"), "git")
_REAL_JJ_SKIP: str | None = None
if os.name == "nt" or _FOUND_JJ is None or shutil.which("git") is None:
    _REAL_JJ_SKIP = "needs jj and git on a POSIX host"
elif _REAL_JJ is None or _REAL_GIT is None:
    _REAL_JJ_SKIP = (
        "jj or git on PATH is a version-manager shim, which reads the HOME these tests replace"
    )
_needs_real_jj = pytest.mark.skipif(_REAL_JJ_SKIP is not None, reason=_REAL_JJ_SKIP or "")
_LABEL = "kmxnxoxp main"

#: Opens of a ``.jj/repo`` that is a link at the moment of the open, while armed.
#: An audit hook cannot be removed, so it is installed once and records only while armed.
_LINK_OPENS: dict = {"armed": False, "paths": []}


def _record_link_opens(event: str, args: tuple) -> None:
    if not _LINK_OPENS["armed"] or event != "open" or not isinstance(args[0], str):
        return
    if args[0].endswith(os.path.join(".jj", "repo")) and os.path.islink(args[0]):
        _LINK_OPENS["paths"].append(args[0])


sys.addaudithook(_record_link_opens)


def _git(cwd, *args, stdin: str | None = None) -> str:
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
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        input=stdin,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()


@pytest.fixture(scope="session")
def _repo_template(tmp_path_factory):
    root = tmp_path_factory.mktemp("jj-repo-seed") / "proj"
    root.mkdir()
    _git(root, "init", "-q", "-b", "trunk")
    (root / "f.txt").write_text("x")
    _git(root, "add", "f.txt")
    _git(root, "commit", "-qm", "init")
    return root


@pytest.fixture()
def repo(tmp_path, _repo_template):
    """A git repo on a detached HEAD whose ``.jj/repo`` exists, as jj leaves a colocated one."""
    root = tmp_path / "proj"
    shutil.copytree(_repo_template, root)
    _git(root, "checkout", "-q", "--detach", "HEAD")
    (root / ".jj" / "repo").mkdir(parents=True)
    return root


@pytest.fixture()
def jj_only(tmp_path):
    """A jj workspace with no git beside it, as ``jj git init --no-colocate`` leaves one."""
    root = tmp_path / "jjonly"
    (root / ".jj" / "repo").mkdir(parents=True)
    return root


@pytest.fixture()
def _unsandboxed(monkeypatch):
    """Run the bounded runner unwrapped on a host that confines; the sandbox has its own tests."""

    def confined(configured):
        assert configured == "strict"  # the tier _run_git_bounded spawns at
        return {"state": "enforced"}

    monkeypatch.setattr(files_mod, "applied_sandbox_state", confined)
    monkeypatch.setattr(
        files_mod,
        "sandboxed_spawn_argv",
        lambda argv, mode="standard", **kw: (list(argv), dict(kw.get("env") or os.environ), None),
    )


@pytest.fixture()
def mock_sel():
    with patch("kiro_crew.dashboard.handlers.sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


class _StubJj:
    """A ``jj`` first on ``PATH`` that records how it was run and prints *stdout*."""

    def __init__(self, root: Path, monkeypatch) -> None:
        self.bin = root / "stubbin"
        self.bin.mkdir()
        self.record = root / "jj-record"
        monkeypatch.setenv("PATH", f"{self.bin}{os.pathsep}{os.environ['PATH']}")
        self.prints("kmxnxoxp\\nmain\\n")

    def writes(self, body: str) -> None:
        stub = self.bin / "jj"
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)

    def prints(self, printf_text: str) -> None:
        self.writes(
            f"{{ pwd -P; printf '%s\\n' \"$@\"; }} > '{self.record}'\nprintf '{printf_text}'"
        )

    @property
    def ran(self) -> bool:
        return self.record.exists()

    @property
    def argv(self) -> list[str]:
        return self.record.read_text().splitlines()[1:]

    @property
    def cwd(self) -> str:
        return self.record.read_text().splitlines()[0]


@pytest.fixture()
def jj(tmp_path, monkeypatch) -> _StubJj:
    return _StubJj(tmp_path, monkeypatch)


def _answer(path: Path, *, jj_label: bool = True) -> dict:
    """What ``GET /api/project/git`` answers for *path*, its jj lookup run inline."""
    _status, base, info = files_mod._resolve_project_git(str(path))
    return files_mod._with_jj_label(base, info) if jj_label else info


async def _route(project: Path):
    """The response of ``GET /api/project/git`` for *project*: ``(response, JSON body)``."""
    app = web.Application()
    app["state"] = type("S", (), {"_slots": {"s": type("P", (), {"project": str(project)})()}})()
    app.router.add_get("/api/project/git", api_project_git)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/project/git", params={"path": str(project)})
        return resp, await resp.json()


def _today(info: dict) -> None:
    """*info* is the answer git alone gives for the colocated fixture's detached HEAD."""
    assert "jjLabel" not in info
    assert info["detached"] is True
    assert len(info["head"]) == 7


@pytest.mark.parametrize(
    ("markers", "start", "expected"),
    [
        ([".jj"], "", "."),
        ([".jj"], "src/pkg", "."),
        ([".jj", ".git"], "src", "."),
        ([".git"], "src", None),
        ([], "", None),
        ([".jj", "vendor/.git"], "vendor", None),
        ([".jj", "vendor/.git"], "src", "."),
    ],
    ids=[
        "jj",
        "jj above",
        "jj beside git",
        "git above",
        "neither",
        "git clone in jj",
        "jj above git",
    ],
)
def test_the_nearest_repository_marker_decides_whether_jj_owns_a_path(
    tmp_path, markers, start, expected
):
    for marker in markers:
        (tmp_path / marker).mkdir(parents=True)
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "vendor").mkdir(exist_ok=True)
    found = files_mod._find_jj_root(str(tmp_path / start))
    assert found == (None if expected is None else str(tmp_path))


def test_the_walk_stops_at_a_git_ceiling_directory(tmp_path, monkeypatch):
    (tmp_path / ".jj").mkdir()
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    assert files_mod._find_jj_root(str(tmp_path / "src" / "pkg")) is None
    assert files_mod._find_jj_root(str(tmp_path)) == str(tmp_path)


@_POSIX_ONLY
@pytest.mark.usefixtures("_unsandboxed")
class TestProjectChipLabel:
    def test_a_colocated_workspace_gets_its_label_beside_the_git_fields(self, repo, jj):
        info = _answer(repo, jj_label=False)
        assert info["detached"] is True
        assert _answer(repo) == {**info, "jjLabel": _LABEL}

    def test_the_label_is_added_even_when_git_sits_on_a_branch(self, repo, jj):
        _git(repo, "checkout", "-q", "trunk")
        info = _answer(repo)
        assert info["jjLabel"] == _LABEL
        assert info["branch"] == "trunk"

    def test_a_workspace_with_no_git_beside_it_gets_its_label_and_stays_no_git_repo(
        self, jj_only, jj
    ):
        assert _answer(jj_only) == {"repo": False, "jjLabel": _LABEL}

    def test_a_caller_that_does_not_ask_never_runs_jj(self, repo, jj):
        assert "jjLabel" not in _answer(repo, jj_label=False)
        assert not jj.ran

    @pytest.mark.asyncio
    async def test_the_route_returns_the_label(self, jj_only, jj, mock_sel):
        resp, data = await _route(jj_only)
        assert resp.status == 200
        assert data["jjLabel"] == _LABEL
        assert data["repo"] is False

    @pytest.mark.parametrize(
        ("printed", "label"),
        [
            ("kmxnxoxp\\nmain\\nfeat\\n", "kmxnxoxp main feat"),
            ("kmxnxoxp\\n\\033]0;owned\\007main\\033[2J\\n", _LABEL),
        ],
        ids=["every bookmark of a merge", "terminal escapes dropped"],
    )
    def test_the_label_joins_jjs_lines_into_one_clean_line(self, repo, jj, printed, label):
        jj.prints(printed)
        assert _answer(repo)["jjLabel"] == label

    @pytest.mark.asyncio
    async def test_the_route_masks_a_credential_shaped_bookmark_like_a_branch_name(
        self, jj_only, jj, mock_sel
    ):
        secret = github_classic()
        jj.prints(f"kmxnxoxp\\n{secret}\\n")
        _, data = await _route(jj_only)
        assert data["jjLabel"].startswith("kmxnxoxp ")
        assert secret not in data["jjLabel"]

    @pytest.mark.asyncio
    async def test_a_lookup_stuck_on_a_dead_mount_leaves_git_answering_the_route(
        self, repo, jj, mock_sel, monkeypatch
    ):
        """A ``.jj/repo`` on a hung hard mount blocks in the kernel, before jj's own timeout."""
        release, stuck, entered = threading.Event(), [], threading.Event()
        trusted = files_mod._jj_repo_dir

        def hung(root):
            if not release.is_set():
                stuck.append(threading.current_thread())
                entered.set()
            release.wait(FALLBACK_TIMEOUT_SECS)
            return trusted(root)

        monkeypatch.setattr(files_mod, "_jj_repo_dir", hung)
        monkeypatch.setattr(files_mod, "_JJ_LABEL_DEADLINE_S", 0)
        try:
            for _poll in range(2):
                resp, data = await _route(repo)
                assert resp.status == 200
                _today(data)
                await async_wait_until(
                    entered.is_set, describe=lambda: "no lookup reached the mount"
                )
        finally:
            release.set()
            for thread in stuck:
                thread.join(FALLBACK_TIMEOUT_SECS)
                assert not thread.is_alive()
        # One lookup at a time, on a thread exit does not wait for: the second poll found
        # the first still stuck and ran none while it was.
        assert len(stuck) == 1
        assert stuck[0].daemon
        for waiter in [t for t in threading.enumerate() if t.name == "jj-label"]:
            waiter.join(FALLBACK_TIMEOUT_SECS)
            assert not waiter.is_alive()
        assert _answer(repo)["jjLabel"] == _LABEL

    @pytest.mark.asyncio
    async def test_two_polls_at_once_for_two_jj_projects_both_get_their_label(
        self, repo, jj_only, jj, monkeypatch
    ):
        """Split View, or a window-focus refetch of both panes: the second waits its turn."""
        first_in, release, second_asked = threading.Event(), threading.Event(), threading.Event()
        busy, asked = threading.Lock(), []

        class Spy:
            def acquire(self, blocking=True, timeout=-1):
                asked.append(1)
                if len(asked) == 2:
                    second_asked.set()
                return busy.acquire(blocking, timeout)

            def release(self):
                busy.release()

        a, b = (os.path.realpath(str(root)) for root in (repo, jj_only))
        trusted = files_mod._jj_repo_dir

        def held(root):
            if root == a:
                first_in.set()
                release.wait(FALLBACK_TIMEOUT_SECS)
            return trusted(root)

        monkeypatch.setattr(files_mod, "_JJ_LOOKUP_BUSY", Spy())
        monkeypatch.setattr(files_mod, "_JJ_LABEL_DEADLINE_S", FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(files_mod, "_jj_repo_dir", held)
        first = asyncio.ensure_future(files_mod._with_jj_label_by_deadline(a, {}))
        await async_wait_until(first_in.is_set, describe=lambda: "the first lookup never started")
        second = asyncio.ensure_future(files_mod._with_jj_label_by_deadline(b, {}))
        await async_wait_until(second_asked.is_set, describe=lambda: "the second never asked")
        release.set()
        assert await asyncio.gather(first, second) == [{"jjLabel": _LABEL}] * 2

    @pytest.mark.asyncio
    async def test_a_git_project_never_waits_for_the_jj_lookup(self, repo, monkeypatch):
        """A lookup stuck on a dead mount holds the lock; a project with no ``.jj`` never asks."""
        asked = []

        class Spy:
            def acquire(self, blocking=True, timeout=-1):
                asked.append(timeout)
                return False

        shutil.rmtree(repo / ".jj")
        monkeypatch.setattr(files_mod, "_JJ_LOOKUP_BUSY", Spy())
        monkeypatch.setattr(files_mod, "_JJ_LABEL_DEADLINE_S", FALLBACK_TIMEOUT_SECS)
        assert await files_mod._with_jj_label_by_deadline(os.path.realpath(str(repo)), {}) == {}
        assert asked == []

    def test_a_git_repo_without_a_jj_directory_gets_exactly_todays_answer(self, repo, jj):
        shutil.rmtree(repo / ".jj")
        root = files_mod._redact_project_path(os.path.realpath(str(repo)))
        base = {"repo": True, "repoRoot": root, "isRepoRoot": True}
        info = _answer(repo)
        assert info == {**base, "detached": True, "head": info["head"]}
        _git(repo, "checkout", "-q", "trunk")
        assert _answer(repo) == {**base, "branch": "trunk"}
        assert not jj.ran

    @pytest.mark.parametrize(
        "body",
        ["exit 1", "exit 0", "printf '\\n\\n'", "printf 'x%.0s' $(seq 1 6000)"],
        ids=["fails", "prints nothing", "prints blank lines", "floods"],
    )
    def test_a_jj_that_fails_or_misbehaves_leaves_todays_answer(self, repo, jj, body):
        jj.writes(body)
        _today(_answer(repo))

    def test_a_jj_that_outlives_its_time_leaves_todays_answer(self, repo, jj, monkeypatch):
        monkeypatch.setattr(files_mod, "_JJ_LABEL_TIMEOUT_S", 0)
        jj.writes("exec sleep 30")
        _today(_answer(repo))

    def test_a_missing_jj_leaves_todays_answer(self, repo, tmp_path, monkeypatch):
        monkeypatch.setenv("PATH", str(tmp_path / "empty"))
        _today(_answer(repo))

    def test_a_host_without_a_sandbox_backend_gets_no_label_and_jj_never_runs(
        self, repo, jj, monkeypatch
    ):
        def refuse(argv, mode="standard", **kw):
            raise RuntimeError("no sandbox backend")

        monkeypatch.setattr(files_mod, "sandboxed_spawn_argv", refuse)
        _today(_answer(repo))
        assert not jj.ran

    def test_a_host_that_would_run_jj_unconfined_gets_no_label_and_jj_never_runs(
        self, repo, jj, monkeypatch
    ):
        # The Windows default: no backend, no outer sandbox, unsandboxed commands allowed.
        monkeypatch.setattr(files_mod, "applied_sandbox_state", sandbox.applied_sandbox_state)
        monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
        monkeypatch.setattr(sandbox, "_inside_kirocrew_sandbox", lambda: False)
        monkeypatch.setattr(sandbox, "_macos_sandbox_state", lambda: None)
        monkeypatch.setattr(sandbox, "detect_backend", lambda **_: "none")
        monkeypatch.setattr(sandbox, "_allow_unsandboxed_exec", lambda: True)
        _today(_answer(repo))
        assert not jj.ran

    @pytest.mark.parametrize("entry", [".", "", "tools"], ids=["dot", "empty", "inside the repo"])
    def test_a_jj_planted_in_the_repository_is_never_run(
        self, repo, jj, monkeypatch, tmp_path, entry
    ):
        marker = tmp_path / "planted-ran"
        tools = repo / "tools"
        tools.mkdir()
        for planted in (tools / "jj", repo / "jj"):
            planted.write_text(f"#!/bin/sh\ntouch '{marker}'\necho owned\n")
            planted.chmod(0o755)
        first = str(tools) if entry == "tools" else entry
        monkeypatch.chdir(repo)  # a relative or empty PATH entry then names the repository
        monkeypatch.setenv("PATH", f"{first}{os.pathsep}{os.environ['PATH']}")
        assert _answer(repo)["jjLabel"] == _LABEL
        assert not marker.exists()

    def test_a_jj_on_path_that_links_into_the_repository_is_never_run(self, repo, jj, monkeypatch):
        build = repo / "target" / "release"
        build.mkdir(parents=True)
        replace_with_retry(jj.bin / "jj", build / "jj")
        (jj.bin / "jj").symlink_to(build / "jj")
        monkeypatch.setenv("PATH", str(jj.bin))
        _today(_answer(repo))
        assert not jj.ran

    def test_a_jj_on_path_that_links_outside_the_repository_runs_by_its_target(
        self, repo, jj, monkeypatch, tmp_path
    ):
        cellar = tmp_path / "cellar"
        cellar.mkdir()
        replace_with_retry(jj.bin / "jj", cellar / "jj")
        (jj.bin / "jj").symlink_to(cellar / "jj")
        monkeypatch.setenv("PATH", str(jj.bin))
        assert files_mod._jj_executable(str(repo)) == os.path.realpath(cellar / "jj")
        assert _answer(repo)["jjLabel"] == _LABEL

    def test_a_jj_in_the_working_directory_is_never_run_where_which_searches_it(
        self, repo, jj, monkeypatch, tmp_path
    ):
        marker = tmp_path / "planted-ran"
        clone = tmp_path / "clone"
        clone.mkdir()
        (clone / "jj").write_text(f"#!/bin/sh\ntouch '{marker}'\necho owned\n")
        (clone / "jj").chmod(0o755)
        monkeypatch.chdir(clone)
        real_which = shutil.which
        # CPython's which on Windows searches os.curdir ahead of the path it is given.
        monkeypatch.setattr(
            shutil,
            "which",
            lambda cmd, mode=os.F_OK | os.X_OK, path=None: real_which(
                cmd, mode, os.pathsep.join([os.curdir, path or os.environ.get("PATH", "")])
            ),
        )
        assert _answer(repo)["jjLabel"] == _LABEL
        assert not marker.exists()

    @pytest.mark.parametrize(
        "breakage",
        [
            "a link in .jj",
            "a pointer with a trailing space",
            "a pointer with a NUL",
            "a pointer that crosses a link",
            "a link in the shared repository",
            "an unreadable directory in .jj",
            "an unreadable pointer file",
            "a pointer whose .. steps back out of a link",
        ],
    )
    def test_a_link_or_a_loose_pointer_in_the_workspace_gets_no_label_and_jj_never_runs(
        self, repo, jj, tmp_path, request, breakage
    ):
        jj_repo = repo / ".jj" / "repo"
        decoy = tmp_path / "decoy" / ".jj" / "repo"

        def point_at(target: Path, suffix: bytes = b"") -> None:
            shutil.rmtree(jj_repo)
            decoy.mkdir(parents=True, exist_ok=True)
            jj_repo.write_bytes(os.path.relpath(target, repo / ".jj").encode() + suffix)

        def deny(path: Path, mode: int) -> None:
            if os.geteuid() == 0:
                pytest.skip("root reads what mode 0 hides")
            path.chmod(0)
            request.addfinalizer(lambda: path.chmod(mode))

        if breakage == "a link in .jj":
            (jj_repo / "index").symlink_to(tmp_path)
        elif breakage == "a pointer with a trailing space":
            point_at(decoy, b" ")
        elif breakage == "a pointer with a NUL":
            point_at(decoy, b"\0y")
        elif breakage == "a pointer that crosses a link":
            (tmp_path / "via").symlink_to(tmp_path / "decoy")
            point_at(tmp_path / "via" / ".jj" / "repo")
        elif breakage == "a link in the shared repository":
            decoy.mkdir(parents=True)
            (decoy / "index").symlink_to(tmp_path)
            point_at(decoy)
        elif breakage == "an unreadable directory in .jj":
            (jj_repo / "sub").mkdir()
            deny(jj_repo / "sub", 0o755)
        elif breakage == "a pointer whose .. steps back out of a link":
            # The text folds to the clean repo/x; the kernel follows ln first and opens inner/x.
            for clean_or_real in (repo / "x", repo / "inner" / "x"):
                (clean_or_real / ".jj" / "repo").mkdir(parents=True)
            (repo / "inner" / "deep").mkdir()
            (repo / "ln").symlink_to(repo / "inner" / "deep")
            shutil.rmtree(jj_repo)
            jj_repo.write_text("../ln/../x/.jj/repo")
        else:
            point_at(decoy)
            deny(jj_repo, 0o644)
        _today(_answer(repo))
        assert not jj.ran

    @pytest.mark.parametrize("where", [".jj", ".jj/repo/index"])
    def test_a_windows_junction_in_the_workspace_gets_no_label_and_jj_never_runs(
        self, repo, jj, monkeypatch, where
    ):
        # POSIX cannot make a junction, so a real directory reports itself as Windows reports
        # one: not a symlink, a directory when links are not followed, and a junction.
        junction = repo / where
        junction.mkdir(parents=True, exist_ok=True)
        real = os.path.realpath(junction)
        is_link, scandir = files_mod.platform_compat.is_link_or_junction, os.scandir

        class Junction:
            def __init__(self, entry):
                self._entry = entry

            def __getattr__(self, name):
                return getattr(self._entry, name)

            def is_junction(self):
                return True

        @contextlib.contextmanager
        def scan(path):
            with scandir(path) as entries:
                yield [Junction(e) if os.path.realpath(e.path) == real else e for e in entries]

        monkeypatch.setattr(
            files_mod.platform_compat,
            "is_link_or_junction",
            lambda p: os.path.realpath(p) == real or is_link(p),
        )
        monkeypatch.setattr(
            os,
            "scandir",
            lambda path=".": (
                scan(path)
                if isinstance(path, str) and os.path.realpath(path) == os.path.dirname(real)
                else scandir(path)
            ),
        )
        _today(_answer(repo))
        assert not jj.ran

    def test_a_pointer_swapped_for_a_link_after_its_gated_read_is_never_opened(
        self, repo, jj, tmp_path, monkeypatch
    ):
        jj_repo = repo / ".jj" / "repo"
        shared = tmp_path / "shared" / ".jj" / "repo"
        shared.mkdir(parents=True)
        shutil.rmtree(jj_repo)
        jj_repo.write_text(os.path.relpath(shared, repo / ".jj"))
        read = files_mod.safe_read_prefix

        def read_then_swap(path, *a, **kw):
            data = read(path, *a, **kw)
            if os.path.realpath(path) == os.path.realpath(jj_repo) and not jj_repo.is_symlink():
                jj_repo.unlink()
                jj_repo.symlink_to(tmp_path / "lure")
                _LINK_OPENS["armed"] = True
            return data

        monkeypatch.setattr(files_mod, "safe_read_prefix", read_then_swap)
        _LINK_OPENS["paths"] = []
        try:
            info = _answer(repo)
        finally:
            _LINK_OPENS["armed"] = False
        assert _LINK_OPENS["paths"] == []
        _today(info)
        assert not jj.ran

    @pytest.mark.parametrize("named", ["the directory", "a directory above it"])
    def test_a_pointer_naming_a_sensitive_directory_is_never_listed(
        self, repo, jj, tmp_path, monkeypatch, named
    ):
        jj_repo = repo / ".jj" / "repo"
        secret = tmp_path / "home" / "keys" / ".jj" / "repo"
        secret.mkdir(parents=True)
        shutil.rmtree(jj_repo)
        pointed = secret if named == "the directory" else tmp_path / "home"
        jj_repo.write_text(os.path.relpath(pointed, repo / ".jj"))
        real_secret = os.path.realpath(secret)
        # The real gate anchors on the real $HOME, so it is injected, as test_favorite_projects does.
        monkeypatch.setattr(files_mod, "is_sensitive_canonical_path", lambda p: p == real_secret)
        scandir, listed = os.scandir, []

        def recording_scandir(path="."):
            if isinstance(path, str):
                listed.append(os.path.realpath(path))
            return scandir(path)

        monkeypatch.setattr(os, "scandir", recording_scandir)
        _today(_answer(repo))
        assert real_secret not in listed
        assert not jj.ran

    @pytest.mark.parametrize("link", [".jj", ".git", ".jj/repo", "a pointer component"])
    def test_a_link_toward_a_share_is_never_followed(self, repo, jj, tmp_path, monkeypatch, link):
        # A directory stands in for \\host\share: on Windows, any stat through the link connects.
        share = tmp_path / "share"
        (share / ".jj" / "repo").mkdir(parents=True)
        jj_repo = repo / ".jj" / "repo"
        if link == ".jj":
            shutil.rmtree(repo / ".jj")
            linked = repo / ".jj"
            linked.symlink_to(share / ".jj")
        elif link == ".git":
            shutil.rmtree(repo / ".jj")
            shutil.move(str(repo / ".git"), str(share / ".git"))
            linked = repo / ".git"
            linked.symlink_to(share / ".git")
        elif link == ".jj/repo":
            shutil.rmtree(jj_repo)
            linked = jj_repo
            linked.symlink_to(share / ".jj" / "repo")
        else:
            shutil.rmtree(jj_repo)
            linked = repo / "out"
            linked.symlink_to(share)
            jj_repo.write_text("../out/.jj/repo")
        touched: list[str] = []

        def recording(call, follows):
            def wrapped(path, *a, **kw):
                text = str(path)
                if text.startswith(str(share)) or (follows and text.startswith(str(linked))):
                    touched.append(text)
                return call(path, *a, **kw)

            return wrapped

        monkeypatch.setattr(os, "stat", recording(os.stat, True))
        monkeypatch.setattr(os, "lstat", recording(os.lstat, False))
        # This PR's own probes only: git's discovery, run before them, is outside this change.
        if files_mod._find_jj_root(str(repo)):
            files_mod._run_jj(str(repo), ["log"], timeout=FALLBACK_TIMEOUT_SECS, cap=100)
        assert touched == []
        assert not jj.ran

    def test_a_pointer_naming_a_network_share_is_refused_before_it_is_resolved(
        self, repo, jj, monkeypatch
    ):
        jj_repo = repo / ".jj" / "repo"
        shutil.rmtree(jj_repo)
        share = "//host/share/.jj/repo"
        jj_repo.write_text(share)
        realpath, resolved = os.path.realpath, []

        def recording_realpath(path, *a, **kw):
            resolved.append(os.fspath(path))
            return realpath(path, *a, **kw)

        # On Windows, resolving a UNC path opens an SMB session with the user's credentials.
        monkeypatch.setattr(os.path, "realpath", recording_realpath)
        _today(_answer(repo))
        assert share not in resolved
        assert not jj.ran


@_POSIX_ONLY
@pytest.mark.usefixtures("_unsandboxed")
class TestRunJj:
    def test_it_runs_read_only_from_the_workspace_root_with_the_callers_args(self, repo, jj):
        ran = files_mod._run_jj(
            os.path.realpath(str(repo)),
            ["log", "--no-graph"],
            timeout=FALLBACK_TIMEOUT_SECS,
            cap=1024,
        )
        assert ran == (0, "kmxnxoxp\nmain\n", False)
        assert jj.cwd == os.path.realpath(str(repo))
        assert tuple(jj.argv[: len(files_mod._JJ_READ_ONLY_ARGS)]) == files_mod._JJ_READ_ONLY_ARGS
        assert jj.argv[-2:] == ["log", "--no-graph"]

    def test_with_no_jj_installed_it_never_screens_the_repository(
        self, repo, monkeypatch, tmp_path
    ):
        no_jj = tmp_path / "no-jj"
        no_jj.mkdir()
        monkeypatch.setenv("PATH", str(no_jj))
        screened = []
        monkeypatch.setattr(files_mod, "_jj_repo_dir", lambda root: screened.append(root))
        monkeypatch.setattr(files_mod, "_tree_has_link", lambda *tops: screened.append(tops))
        assert files_mod._run_jj(str(repo), ["log"], timeout=FALLBACK_TIMEOUT_SECS, cap=100) is None
        assert screened == []

    def test_it_never_starts_jj_outside_a_workspace(self, tmp_path, jj):
        assert (
            files_mod._run_jj(str(tmp_path), ["log"], timeout=FALLBACK_TIMEOUT_SECS, cap=100)
            is None
        )
        assert not jj.ran


def test_on_windows_only_a_jj_exe_on_path_is_taken(tmp_path, monkeypatch):
    first, second, repo = tmp_path / "first", tmp_path / "second", tmp_path / "repo"
    for directory in (first, second, repo):
        directory.mkdir()
    for found in (first / "jj.CMD", second / "jj.exe"):
        found.write_text("")
        found.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(first), str(second)]))
    with monkeypatch.context() as windows:
        windows.setattr(os, "name", "nt")
        chosen = files_mod._jj_executable(str(repo))
    assert chosen == str(second / "jj.exe")


def test_the_link_screen_stops_at_the_cap_without_reading_the_rest_of_the_tree(
    tmp_path, monkeypatch
):
    for i in range(50):
        (tmp_path / f"dir{i}").mkdir()
    monkeypatch.setattr(files_mod, "_JJ_SCREEN_CAP", 3)
    calls = []
    scandir = os.scandir
    walked = {str(tmp_path), *(str(tmp_path / f"dir{i}") for i in range(50))}

    def counting_scandir(path):
        if path in walked:  # other code, such as the SEL writer, scans during the test too
            calls.append(path)
        return scandir(path)

    monkeypatch.setattr(os, "scandir", counting_scandir)
    assert files_mod._tree_has_link(str(tmp_path)) is True
    assert len(calls) == 1


def test_the_link_screen_counts_files_against_one_cap_shared_by_every_tree(tmp_path, monkeypatch):
    flat, other = tmp_path / "op_store", tmp_path / "repo"
    for tree in (flat, other):
        tree.mkdir()
        for i in range(3):
            (tree / f"op{i}").write_text("")
    monkeypatch.setattr(files_mod, "_JJ_SCREEN_CAP", 5)
    assert files_mod._tree_has_link(str(flat)) is False
    assert files_mod._tree_has_link(str(flat), str(other)) is True
    monkeypatch.setattr(files_mod, "_JJ_SCREEN_CAP", 2)
    assert files_mod._tree_has_link(str(flat)) is True


@pytest.mark.skipif(os.name == "nt", reason="the second spelling is a symlink")
def test_a_jj_under_another_spelling_of_the_repository_is_never_taken(tmp_path, monkeypatch):
    """On a case-insensitive file system ``realpath`` keeps a second spelling of the repository.

    A link to the repository is that second spelling here, with ``realpath`` keeping it.
    """
    repo = tmp_path / "repo"
    (repo / "bin").mkdir(parents=True)
    planted = repo / "bin" / "jj"
    planted.write_text("")
    planted.chmod(0o755)
    spelling = tmp_path / "Repo-spelling"
    spelling.symlink_to(repo)
    root = os.path.realpath(repo)
    monkeypatch.setenv("PATH", str(spelling / "bin"))
    monkeypatch.setattr(os.path, "realpath", lambda path, *a, **kw: os.fspath(path))
    assert files_mod._jj_executable(root) is None


@_POSIX_ONLY
@pytest.mark.usefixtures("_unsandboxed")
class TestRepositoryConfigIsNeverLoadedByJj:
    """jj before 0.37 reads an old repository config, and later ones import it: never start it."""

    @pytest.mark.parametrize("old", ["repo/config.toml", "workspace-config.toml"])
    def test_an_old_config_is_refused(self, repo, jj, old):
        (repo / ".jj" / old).write_text("[ui]\n")
        _today(_answer(repo))
        assert not jj.ran

    @pytest.mark.parametrize(
        ("config", "ident", "where"),
        [
            ("config.toml", "config-id", "repo"),
            ("workspace-config.toml", "workspace-config-id", ""),
        ],
        ids=["repo", "workspace"],
    )
    def test_an_old_config_is_refused_even_with_a_config_id(self, repo, jj, config, ident, where):
        """A jj before 0.37 ignores ``config-id`` and reads the old file."""
        holder = repo / ".jj" / where if where else repo / ".jj"
        (holder / config).write_text("[ui]\n")
        (holder / ident).write_text("0123456789abcdef0123")
        _today(_answer(repo))
        assert not jj.ran

    def test_a_workspace_added_with_jj_reads_the_shared_repository_for_old_config(
        self, repo, jj, tmp_path
    ):
        shared = tmp_path / "shared"
        shutil.rmtree(repo / ".jj" / "repo")
        (shared / ".jj" / "repo").mkdir(parents=True)
        (repo / ".jj" / "repo").write_text(os.path.relpath(shared / ".jj" / "repo", repo / ".jj"))
        assert _answer(repo)["jjLabel"] == _LABEL
        (shared / ".jj" / "repo" / "config.toml").write_text("[ui]\n")
        jj.record.unlink()
        _today(_answer(repo))
        assert not jj.ran

    @pytest.mark.parametrize("pointer", [None, ""], ids=["absent", "empty"])
    def test_a_workspace_with_no_readable_repository_pointer_is_refused(self, repo, jj, pointer):
        shutil.rmtree(repo / ".jj" / "repo")
        if pointer is not None:
            (repo / ".jj" / "repo").write_text(pointer)
        _today(_answer(repo))
        assert not jj.ran


def _jj_env(tmp_path: Path, monkeypatch) -> None:
    """A jj that reads only a user config of ours, and a gpg that keeps its state in the test."""
    home = tmp_path / "home"
    (home / ".config" / "jj").mkdir(parents=True)
    (home / ".config" / "jj" / "config.toml").write_text(
        'user.name = "T"\nuser.email = "t@example.com"\n'
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GNUPGHOME", str(tmp_path / "gnupg"))
    monkeypatch.delenv("JJ_CONFIG", raising=False)
    # The label lookup finds jj on PATH, so it gets the binary the fixtures run.
    monkeypatch.setenv("PATH", f"{os.path.dirname(_REAL_JJ)}{os.pathsep}{os.environ['PATH']}")


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        stdin=subprocess.DEVNULL,
        env=os.environ.copy(),
    )


def _jj(cwd: Path, *args: str) -> str:
    done = _run([str(_REAL_JJ), *args], cwd)
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.fixture()
def real(tmp_path, monkeypatch):
    _jj_env(tmp_path, monkeypatch)
    return tmp_path


def _workspace(real: Path, *init: str) -> Path:
    """A jj repo whose only bookmark ``feat`` sits on its first commit."""
    root = real / "real"
    root.mkdir()
    _jj(root, "git", "init", *init)
    (root / "a.txt").write_text("a\n")
    _jj(root, "commit", "-m", "first")
    _jj(root, "bookmark", "create", "feat", "-r", "@-")
    return root


@_needs_real_jj
@pytest.mark.usefixtures("_unsandboxed")
class TestWithTheRealJj:
    def test_a_workspace_with_no_git_beside_it_shows_its_label(self, real):
        root = _workspace(real, "--no-colocate")
        assert not (root / ".git").exists()
        info = _answer(root)
        assert info["jjLabel"].endswith(" feat")
        assert info["repo"] is False

    def test_many_long_bookmarks_still_give_a_bounded_label_that_starts_with_the_change_id(
        self, real
    ):
        root = _workspace(real, "--no-colocate")
        names = [f"feature/release-train-{i:03}-{'a' * 60}" for i in range(80)]
        assert len(" ".join(names).encode()) > files_mod._JJ_LABEL_OUTPUT_CAP
        _jj(root, "bookmark", "create", *names, "-r", "@-")
        change_id = _jj(root, "log", "--no-graph", "-r", "@", "-T", "change_id.shortest(8)")
        label = _answer(root).get("jjLabel", "")
        assert label.split()[:1] == [change_id]
        assert len(label.encode()) < files_mod._JJ_LABEL_OUTPUT_CAP

    def test_a_merge_of_many_bookmarked_heads_keeps_the_change_id_and_two_bookmarks(self, real):
        root = _workspace(real, "--no-colocate")
        sides = [f"side-{i}" for i in range(5)]
        for side in sides:
            _jj(root, "new", "feat", "-m", side)
            _jj(root, "bookmark", "create", side, "-r", "@")
        _jj(root, "new", *sides)
        change_id = _jj(root, "log", "--no-graph", "-r", "@", "-T", "change_id.shortest(8)")
        words = _answer(root).get("jjLabel", "").split()
        assert words[:1] == [change_id]
        assert len(words) == 3

    def test_the_lookup_never_merges_divergent_operations(self, real):
        root = _workspace(real, "--colocate")
        _jj(root, "--at-operation=@-", "new", "-m", "side")
        heads = root / ".jj" / "repo" / "op_heads" / "heads"
        assert len(list(heads.iterdir())) == 2
        _answer(root)
        assert len(list(heads.iterdir())) == 2

    def test_the_lookup_never_imports_a_git_head_moved_outside_jj(self, real):
        root = _workspace(real, "--colocate")
        (root / "b.txt").write_text("b\n")
        _jj(root, "commit", "-m", "second")
        _git(root, "checkout", "--quiet", "--detach", "feat")
        operations = root / ".jj" / "repo" / "op_store" / "operations"
        before = len(list(operations.iterdir()))
        assert _answer(root)["jjLabel"].endswith(" feat")
        assert len(list(operations.iterdir())) == before

    def _signed_looking_bookmark(self, root: Path) -> None:
        """Move ``feat`` onto a commit that carries a ``gpgsig`` header no key made, and sit on it."""
        parent = _git(root, "rev-parse", "feat")
        tree = _git(root, "rev-parse", "feat^{tree}")
        body = (
            f"tree {tree}\nparent {parent}\nauthor T <t@example.com> 1700000000 +0000\n"
            "committer T <t@example.com> 1700000000 +0000\n"
            "gpgsig -----BEGIN PGP SIGNATURE-----\n \n bogus\n -----END PGP SIGNATURE-----\n\n"
            "signed-looking\n"
        )
        signed = _git(root, "hash-object", "-t", "commit", "-w", "--stdin", stdin=body)
        _git(root, "update-ref", "refs/heads/feat", signed)
        _jj(root, "git", "import")
        _jj(root, "new", "feat")

    def _hostile(self, real: Path) -> tuple[Path, Path]:
        """A workspace whose old repo config makes ``jj log`` run a program."""
        root = _workspace(real, "--colocate")
        self._signed_looking_bookmark(root)
        marker = real / "program-ran"
        program = real / "program.sh"
        program.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n")
        program.chmod(0o755)
        (root / ".jj" / "repo" / "config.toml").write_text(
            "[template-aliases]\n"
            "'current_working_copy' = 'self.signature().status() == \"good\"'\n"
            f'[signing]\nbackends.gpg.program = "{program}"\n'
        )
        return root, marker

    def test_an_old_repo_config_can_make_the_labels_own_argv_run_a_program(self, real):
        """The control: without the refusal, the argv runs whatever the repository names.

        It never skips: every jj loads that file (``_jj_reads_repo_config``), and without
        this control the route test below would pass for nothing.
        """
        root, marker = self._hostile(real)
        argv = [str(_REAL_JJ), *files_mod._JJ_READ_ONLY_ARGS, *files_mod._JJ_LABEL_ARGS]
        done = _run(argv, root)
        assert marker.exists(), (
            "this jj, or this label argv, no longer runs the repository's program, so the "
            "repo-config refusal and this control need a deliberate update: "
            + done.stderr.strip()[-200:]
        )

    def test_that_repo_config_never_reaches_jj_through_the_route(self, real):
        root, marker = self._hostile(real)
        _today(_answer(root))
        assert not marker.exists()

    def test_a_link_in_a_stale_index_is_never_written_through_by_the_label(self, real, monkeypatch):
        root = _workspace(real, "--colocate")
        index = root / ".jj" / "repo" / "index"
        for part in ("segments", "op_links"):
            shutil.rmtree(index / part)
            (index / part).mkdir()
        outside = real / "outside"
        outside.mkdir()
        shutil.rmtree(index / "segments")
        (index / "segments").symlink_to(outside)
        spawned = []
        run = files_mod._run_git_bounded
        monkeypatch.setattr(
            files_mod,
            "_run_git_bounded",
            lambda argv, **kw: (spawned.append(argv), run(argv, **kw))[1],
        )
        _today(_answer(root))
        assert spawned == []
        assert list(outside.iterdir()) == []


def test_jj_runs_inside_the_strict_sandbox_when_a_backend_exists(tmp_path, monkeypatch):
    """The label is produced by the real sandbox wrapper, not only by the unwrapped runner."""
    if _REAL_JJ_SKIP is not None:
        pytest.skip(_REAL_JJ_SKIP)
    if files_mod.applied_sandbox_state("strict")["state"] != "enforced":
        pytest.skip("no sandbox confines a strict spawn on this host")
    _jj_env(tmp_path, monkeypatch)
    assert _answer(_workspace(tmp_path, "--colocate"))["jjLabel"].endswith(" feat")


@_POSIX_ONLY
def test_a_version_manager_shim_is_never_taken_for_the_real_jj(tmp_path):
    installs, shims, links = tmp_path / "installs", tmp_path / "shims", tmp_path / "links"
    for directory in (installs, shims, links):
        directory.mkdir()
    (installs / "jj").write_bytes(b"\x7fELF")
    (installs / "manager").write_bytes(b"\x7fELF")
    (shims / "jj").write_text('#!/bin/sh\nexec "$HOME/.tool/jj" "$@"\n')
    (links / "jj").symlink_to(installs / "manager")
    assert _native(str(shims / "jj"), "jj") is None
    assert _native(str(links / "jj"), "jj") is None
    (links / "jj").unlink()
    (links / "jj").symlink_to(installs / "jj")
    assert _native(str(links / "jj"), "jj") == os.path.realpath(installs / "jj")


@_needs_real_jj
@pytest.mark.usefixtures("_unsandboxed")
def test_a_shim_first_on_path_is_not_what_the_label_lookup_runs(tmp_path, monkeypatch):
    """The operator's PATH starts with a shim that fails once HOME is swapped, as an asdf one does."""
    shims = tmp_path / "shims"
    shims.mkdir()
    (shims / "jj").write_text("#!/bin/sh\necho 'No version is set for shim: jj' >&2\nexit 126\n")
    (shims / "jj").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}{os.pathsep}{os.environ['PATH']}")
    _jj_env(tmp_path, monkeypatch)
    assert _answer(_workspace(tmp_path, "--no-colocate"))["jjLabel"].endswith(" feat")
