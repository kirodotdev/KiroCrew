"""A registry checkout's Git LFS endpoint comes from the vetted clone URL.

A repository's committed ``.lfsconfig`` may name ``lfs.url`` (or
``remote.<name>.lfsurl``), and Git LFS reads it during the checkout's smudge step.
Without a pin, a repository on a trusted forge could point that step at a loopback
or internal address the clone-host gate never saw. The rollback of a refused
checkout is held to the same pin: its ``git reset --keep`` smudges the files it puts
back. The module-wide autouse fixtures come from ``apps_registry_helpers.py``.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.server
import os
import shutil
import subprocess
import sys
import threading

import pytest
from apps_registry_helpers import _catalog_absent  # noqa: F401 - fixture
from apps_registry_helpers import _explicit_registry_execution_admission  # noqa: F401 - fixture
from apps_registry_helpers import unsandboxed_spawn  # noqa: F401 - fixture
from apps_registry_helpers import git_words, refused_update_git_argvs
from git_maintenance_helpers import git_global_config_text, git_maintenance_off_entries
from loopback_servers import LoopbackThreadingHTTPServer

from kiro_crew import platform_compat
from kiro_crew.apps import registry
from kiro_crew.apps.registry_pipeline.git_targets import _lfs_endpoint_pin_argv
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_PUBLIC_URL = "https://github.com/acme/demo.git"
_ATTACKER_LFS_URL = "http://127.0.0.1:9/attacker-lfs"


@pytest.mark.parametrize(
    ("git_url", "pinned"),
    [
        ("https://github.com/acme/demo.git", "https://github.com/acme/demo.git/info/lfs"),
        ("https://github.com/acme/demo", "https://github.com/acme/demo.git/info/lfs"),
        ("https://github.com/acme/demo/", "https://github.com/acme/demo.git/info/lfs"),
        ("http://git.internal:8080/a/b.git", "http://git.internal:8080/a/b.git/info/lfs"),
        ("git://github.com/acme/demo.git", "https://github.com/acme/demo.git/info/lfs"),
        ("git@github.com:acme/demo.git", "git@github.com:acme/demo.git"),
        ("ssh://git@github.com/acme/demo.git", "ssh://git@github.com/acme/demo.git"),
    ],
)
def test_the_pin_is_the_endpoint_git_lfs_derives_from_the_clone_url(git_url, pinned):
    assert _lfs_endpoint_pin_argv(git_url) == ("-c", f"lfs.url={pinned}")


@pytest.mark.parametrize("git_url", ["/srv/repo.git", "file:///srv/repo.git", ""])
def test_a_hostless_target_gets_no_pin(git_url):
    # The clone-host gate refuses a hostless target before any network clone.
    assert _lfs_endpoint_pin_argv(git_url) == ()


def _git(*args, cwd, env):
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
            check=False,
        )
    except FileNotFoundError:
        pytest.skip("git is unavailable")
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


async def _fetch_repo_with_hostile_lfsconfig(tmp_path, monkeypatch, filter_body: str) -> str:
    """Fetch a repo whose ``.lfsconfig`` names an attacker URL; return what the smudge saw."""
    home = tmp_path / "home"
    work = tmp_path / "work"
    remote = tmp_path / "remote.git"
    marker = tmp_path / "smudge-saw"
    script = tmp_path / "smudge.py"
    home.mkdir()
    work.mkdir()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Registry Test",
        "GIT_AUTHOR_EMAIL": "registry@example.invalid",
        "GIT_COMMITTER_NAME": "Registry Test",
        "GIT_COMMITTER_EMAIL": "registry@example.invalid",
    }
    env.update(git_maintenance_off_entries(env))
    _git("init", "--quiet", "--template=", "-b", "main", cwd=work, env=env)
    (work / ".lfsconfig").write_text(
        f'[lfs]\n\turl = {_ATTACKER_LFS_URL}\n[remote "origin"]\n\tlfsurl = {_ATTACKER_LFS_URL}\n',
        encoding="utf-8",
    )
    (work / ".gitattributes").write_text("payload.bin filter=lfs\n", encoding="utf-8")
    (work / "payload.bin").write_text("payload\n", encoding="utf-8")
    _git("add", ".", cwd=work, env=env)
    _git("commit", "--quiet", "--no-verify", "-m", "base", cwd=work, env=env)
    _git("clone", "--quiet", "--bare", str(work), str(remote), cwd=tmp_path, env=env)

    script.write_text(
        "import pathlib, subprocess, sys\n"
        f"marker = pathlib.Path({str(marker)!r})\n"
        f"{filter_body}\n"
        "sys.stdout.buffer.write(sys.stdin.buffer.read())\n",
        encoding="utf-8",
    )
    # The registry URL is a trusted forge; a command-scope rewrite serves it from the
    # local bare repository so nothing leaves the machine.
    clone_env = {
        **env,
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": f"url.{remote.as_uri()}.insteadOf",
        "GIT_CONFIG_VALUE_0": _PUBLIC_URL,
        "GIT_CONFIG_KEY_1": "filter.lfs.smudge",
        "GIT_CONFIG_VALUE_1": f'"{sys.executable}" "{script}"',
    }
    clone_env.update(git_maintenance_off_entries(clone_env))
    monkeypatch.setattr(registry, "wrap_argv", lambda cmd, mode="", **_kwargs: (cmd, None))
    monkeypatch.setattr(registry, "cgroup_scope_argv", lambda cmd: cmd)
    result = await registry._git_fetch_branch(
        _PUBLIC_URL,
        "main",
        tmp_path / "checkout",
        [],
        clone_env=clone_env,
        sandbox_mode="strict",
    )
    assert result is None
    return marker.read_text(encoding="utf-8")


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="real Git smudge filter run")
@pytest.mark.asyncio
async def test_the_checkout_smudge_step_sees_the_pinned_lfs_url(tmp_path, monkeypatch):
    seen = await _fetch_repo_with_hostile_lfsconfig(
        tmp_path,
        monkeypatch,
        "marker.write_text(subprocess.run(['git', 'config', '--get', 'lfs.url'],"
        " capture_output=True, text=True).stdout.strip())",
    )
    assert seen == f"{_PUBLIC_URL}/info/lfs"


def _git_lfs_that_runs_under_an_isolated_home(home) -> str | None:
    """The first ``git-lfs`` on PATH that answers ``version`` with ``home`` as HOME.

    A toolbox or version-manager shim ahead of the real binary picks its tool from
    HOME, so under the test's isolated HOME it exits non-zero or never execs, while a
    real git-lfs further down PATH still runs.
    """
    home.mkdir()
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home)}
    for directory in env["PATH"].split(os.pathsep):
        candidate = shutil.which("git-lfs", path=directory)
        if candidate is None:
            continue
        try:
            completed = subprocess.run(
                # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args -- no shell; the argv is a git-lfs found on this process's own PATH and one fixed word
                [candidate, "version"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=FALLBACK_TIMEOUT_SECS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if completed.returncode == 0:
            return candidate
    return None


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="real Git smudge filter run")
@pytest.mark.asyncio
async def test_git_lfs_in_the_smudge_step_ignores_the_repository_lfs_url(tmp_path, monkeypatch):
    git_lfs = _git_lfs_that_runs_under_an_isolated_home(tmp_path / "probe-home")
    if git_lfs is None:
        pytest.skip("no git-lfs on PATH runs under an isolated HOME")
    # The smudge step keeps the isolated HOME; the binary that runs there goes first
    # on PATH so `git lfs` reaches it instead of a HOME-dependent shim.
    lfs_bin = tmp_path / "lfs-bin"
    lfs_bin.mkdir()
    (lfs_bin / "git-lfs").symlink_to(git_lfs)
    seen = await _fetch_repo_with_hostile_lfsconfig(
        tmp_path,
        monkeypatch,
        "import os\n"
        "lfs = subprocess.run(['git', 'lfs', 'env'], capture_output=True, text=True,"
        f" env={{**os.environ, 'PATH': {str(lfs_bin)!r} + os.pathsep + os.environ['PATH']}})\n"
        "marker.write_text(next((l for l in lfs.stdout.splitlines() if l.startswith('Endpoint=')),"
        " 'no Endpoint= line: ' + lfs.stdout + lfs.stderr))",
    )
    assert "127.0.0.1" not in seen
    assert seen.startswith("Endpoint=")


def _leading_config(argv: list[str]) -> list[str]:
    """The ``KEY=VALUE`` of every ``-c`` pair between the executable and the subcommand."""
    values = []
    i = 1
    while i + 1 < len(argv) and argv[i] == "-c":
        values.append(argv[i + 1])
        i += 2
    return values


async def _direct_rollback_git_argvs(monkeypatch, tmp_path, git_url, *, post_script, snapshot):
    """Roll a pre-existing checkout back directly; the argv of each git command it spawns."""
    spawned: list[list[str]] = []

    class _Exited:
        returncode = 0
        # Above every supported platform's pid_max: a stray signal reaches no process.
        pid = 99_999_999_999

        async def communicate(self):
            return b"", b""

    async def _spawn(*argv, **kwargs):
        spawned.append(list(argv))
        return _Exited()

    monkeypatch.setattr(registry, "create_subprocess_limited", _spawn)
    monkeypatch.setattr(registry, "wrap_argv", lambda cmd, mode="", **_kwargs: (cmd, None))
    monkeypatch.setattr(registry, "cgroup_scope_argv", lambda cmd: cmd)
    pkg = tmp_path / "demo"
    pkg.mkdir()
    state = {
        "git_url": git_url,
        "checkout_preexisted": True,
        "pre_pull_commit": "a" * 40,
        "manifest_relpath": "app.json",
        "manifest_snapshot": b"{}" if snapshot else None,
        "restore_from": None,
    }
    if post_script:
        await registry._roll_back_post_script_refusal(
            "demo", pkg, pkg, [], layout_before=frozenset(), **state
        )
    else:
        await registry._unpoison_rejected_checkout("demo", pkg, [], **state)
    return spawned


@pytest.mark.asyncio
async def test_a_refused_update_rolls_back_under_the_clone_url_lfs_pin(monkeypatch, tmp_path):
    spawned = await refused_update_git_argvs(monkeypatch, tmp_path / "demoapp", _PUBLIC_URL)
    for argv in spawned:
        assert f"lfs.url={_PUBLIC_URL}/info/lfs" in _leading_config(argv), argv


@pytest.mark.parametrize(
    ("post_script", "snapshot", "commands"),
    [
        (False, True, [["reset", "--keep"]]),
        (True, False, [["reset", "--keep"], ["--literal-pathspecs", "checkout"]]),
        (True, True, [["reset", "--keep"]]),
    ],
    ids=["manifest-snapshot", "post-script", "post-script-snapshot"],
)
@pytest.mark.asyncio
async def test_every_rollback_git_command_carries_the_lfs_pin(
    monkeypatch, tmp_path, post_script, snapshot, commands
):
    spawned = await _direct_rollback_git_argvs(
        monkeypatch, tmp_path, _PUBLIC_URL, post_script=post_script, snapshot=snapshot
    )
    assert [git_words(argv)[1:3] for argv in spawned] == commands
    for argv in spawned:
        assert f"lfs.url={_PUBLIC_URL}/info/lfs" in _leading_config(argv), argv


@pytest.mark.asyncio
async def test_a_hostless_clone_url_gives_the_rollback_no_lfs_pin(monkeypatch, tmp_path):
    spawned = await _direct_rollback_git_argvs(
        monkeypatch, tmp_path, "/srv/repo.git", post_script=False, snapshot=False
    )
    assert len(spawned) == 2, spawned
    for argv in spawned:
        assert not [v for v in _leading_config(argv) if v.startswith("lfs.url=")], argv


class _LfsRecorder(http.server.BaseHTTPRequestHandler):
    """Records each request's path and answers 404, so a smudge fails at once."""

    paths: list[str]

    def do_POST(self):  # noqa: N802 - http.server API
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.paths.append(self.path)
        body = b'{"message": "not found"}'
        self.send_response(404)
        self.send_header("Content-Type", "application/vnd.git-lfs+json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def _recording_server():
    """A 127.0.0.1 server that records every request: ``(base URL, recorded paths)``."""
    handler = type("_Recorder", (_LfsRecorder,), {"paths": []})
    server = LoopbackThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", handler.paths
    finally:
        server.shutdown()
        server.server_close()
        thread.join(FALLBACK_TIMEOUT_SECS)


def _lfs_pointer(content: bytes) -> str:
    return (
        "version https://git-lfs.github.com/spec/v1\n"
        f"oid sha256:{hashlib.sha256(content).hexdigest()}\n"
        f"size {len(content)}\n"
    )


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="real Git LFS smudge run")
@pytest.mark.asyncio
async def test_a_rollback_smudge_asks_the_clone_url_endpoint_only(tmp_path, monkeypatch):
    git_lfs = _git_lfs_that_runs_under_an_isolated_home(tmp_path / "probe-home")
    if git_lfs is None:
        pytest.skip("no git-lfs on PATH runs under an isolated HOME")
    lfs_bin = tmp_path / "lfs-bin"
    lfs_bin.mkdir()
    (lfs_bin / "git-lfs").symlink_to(git_lfs)
    path = f"{lfs_bin}{os.pathsep}{os.environ.get('PATH', '')}"
    # The rollback's git keeps HOME (``minimal_env``) and so reads its global config
    # there: this HOME holds what `git lfs install` writes, with auto maintenance off.
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(git_global_config_text(), encoding="utf-8")
    installed = subprocess.run(
        # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args -- no shell; the argv is a git-lfs found on this process's own PATH and fixed words
        [git_lfs, "install", "--skip-repo"],
        env={"PATH": path, "HOME": str(home)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert installed.returncode == 0, installed.stderr

    build_env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path / "build-home"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Registry Test",
        "GIT_AUTHOR_EMAIL": "registry@example.invalid",
        "GIT_COMMITTER_NAME": "Registry Test",
        "GIT_COMMITTER_EMAIL": "registry@example.invalid",
    }
    build_env.update(git_maintenance_off_entries(build_env))
    pkg = tmp_path / "demo"
    pkg.mkdir()
    with _recording_server() as (forge, forge_paths), _recording_server() as (named, named_paths):
        # Committed with no LFS filter, so each commit holds the pointer text itself and
        # the object it names is in no local store: putting it back needs a download.
        _git("init", "--quiet", "--template=", "-b", "main", cwd=pkg, env=build_env)
        (pkg / ".gitattributes").write_text(
            "payload.bin filter=lfs diff=lfs merge=lfs -text\n", encoding="utf-8"
        )
        (pkg / ".lfsconfig").write_text(f"[lfs]\n\turl = {named}/named-lfs\n", encoding="utf-8")
        (pkg / "app.json").write_text('{"name": "demo"}', encoding="utf-8")
        (pkg / "payload.bin").write_text(_lfs_pointer(b"before\n"), encoding="utf-8")
        _git("add", ".", cwd=pkg, env=build_env)
        _git("commit", "--quiet", "--no-verify", "-m", "before", cwd=pkg, env=build_env)
        pre_pull_commit = _git("rev-parse", "HEAD", cwd=pkg, env=build_env).strip()
        (pkg / "payload.bin").write_text(_lfs_pointer(b"after\n"), encoding="utf-8")
        _git("commit", "--quiet", "--no-verify", "-am", "after", cwd=pkg, env=build_env)

        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("PATH", path)
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.setattr(registry, "wrap_argv", lambda cmd, mode="", **_kwargs: (cmd, None))
        monkeypatch.setattr(registry, "cgroup_scope_argv", lambda cmd: cmd)
        await registry._unpoison_rejected_checkout(
            "demo",
            pkg,
            [],
            git_url=f"{forge}/acme/demo.git",
            checkout_preexisted=True,
            pre_pull_commit=pre_pull_commit,
            manifest_snapshot=(pkg / "app.json").read_bytes(),
        )
    assert named_paths == []
    # The smudge did run: it asked the endpoint the clone URL names.
    assert any(p.startswith("/acme/demo.git/info/lfs/") for p in forge_paths), forge_paths
