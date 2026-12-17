"""A registry checkout's Git LFS endpoint comes from the vetted clone URL.

A repository's committed ``.lfsconfig`` may name ``lfs.url`` (or
``remote.<name>.lfsurl``), and Git LFS reads it during the checkout's smudge step.
Without a pin, a repository on a trusted forge could point that step at a loopback
or internal address the clone-host gate never saw. The pin covers the LFS API
request only, not the download URLs its answer names, so the checkouts made before
any install (the registry index, the app manifest and the store-page blob fetches)
send Git LFS no request at all, while an install checkout still runs the smudge. The
module-wide autouse fixtures come from ``apps_registry_helpers.py``.
"""

from __future__ import annotations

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


def _lfs_pointer(content: bytes) -> str:
    return (
        "version https://git-lfs.github.com/spec/v1\n"
        f"oid sha256:{hashlib.sha256(content).hexdigest()}\n"
        f"size {len(content)}\n"
    )


class _GitWithLfsApi(http.server.BaseHTTPRequestHandler):
    """``git http-backend`` over the bare repositories under ``root``, plus their Git LFS API.

    Every LFS API request is recorded in ``lfs`` and answered 404; every other
    request is recorded in ``git`` and served by ``git http-backend``.
    """

    root: str
    git: list[str]
    lfs: list[str]

    def _serve(self):
        path, _, query = self.path.partition("?")
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if "/info/lfs/" in path:
            self.lfs.append(f"{self.command} {path}")
            payload, status, headers = b'{"message": "not found"}', 404, []
            headers.append(("Content-Type", "application/vnd.git-lfs+json"))
        else:
            self.git.append(f"{self.command} {path}")
            env = {
                "PATH": os.environ.get("PATH", ""),
                "GIT_PROJECT_ROOT": self.root,
                "GIT_HTTP_EXPORT_ALL": "1",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "HOME": self.root,
                "REQUEST_METHOD": self.command,
                "PATH_INFO": path,
                "QUERY_STRING": query,
                "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": str(len(body)),
            }
            for name in ("Content-Encoding", "Git-Protocol"):
                if self.headers.get(name):
                    env["HTTP_" + name.upper().replace("-", "_")] = self.headers[name]
            out = subprocess.run(
                ["git", "http-backend"],
                input=body,
                capture_output=True,
                env=env,
                timeout=FALLBACK_TIMEOUT_SECS,
                check=False,
            ).stdout
            head, _, payload = out.partition(b"\r\n\r\n")
            status, headers = 200, []
            for line in head.decode("latin-1").split("\r\n"):
                key, _, value = line.partition(":")
                if key.lower() == "status":
                    status = int(value.split()[0])
                elif key:
                    headers.append((key, value.strip()))
        self.send_response(status)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _serve

    def log_message(self, *args):
        pass


@pytest.fixture
def lfs_registry(tmp_path, monkeypatch):
    """A registry repository served on 127.0.0.1 whose files include Git LFS pointers.

    The operator's HOME holds what ``git lfs install`` writes, so a checkout under
    ``minimal_env`` runs the Git LFS smudge. Yields ``(url, commit, server handler)``.
    """
    git_lfs = _git_lfs_that_runs_under_an_isolated_home(tmp_path / "probe-home")
    if git_lfs is None:
        pytest.skip("no git-lfs on PATH runs under an isolated HOME")
    lfs_bin = tmp_path / "lfs-bin"
    lfs_bin.mkdir()
    (lfs_bin / "git-lfs").symlink_to(git_lfs)
    path = f"{lfs_bin}{os.pathsep}{os.environ.get('PATH', '')}"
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
    work = tmp_path / "work"
    (work / "apps" / "demo").mkdir(parents=True)
    (work / "assets").mkdir()
    # Committed with no LFS filter, so each commit holds the pointer text itself and
    # the object it names is in no local store: checking it out needs a download.
    _git("init", "--quiet", "--template=", "-b", "main", cwd=work, env=build_env)
    (work / ".gitattributes").write_text(
        "*.bin filter=lfs diff=lfs merge=lfs -text\n"
        "assets/logo.png filter=lfs diff=lfs merge=lfs -text\n",
        encoding="utf-8",
    )
    (work / "app-registry.json").write_text(
        '[{"name": "demo", "subdirectory": "apps/demo"}]', encoding="utf-8"
    )
    (work / "apps" / "demo" / "app.json").write_text('{"name": "demo"}', encoding="utf-8")
    (work / "canary.bin").write_text(_lfs_pointer(b"canary\n"), encoding="utf-8")
    (work / "assets" / "logo.png").write_text(_lfs_pointer(b"png\n"), encoding="utf-8")
    _git("add", ".", cwd=work, env=build_env)
    _git("commit", "--quiet", "--no-verify", "-m", "registry", cwd=work, env=build_env)
    commit = _git("rev-parse", "HEAD", cwd=work, env=build_env).strip()
    root = tmp_path / "srv"
    root.mkdir()
    _git(
        "clone", "--quiet", "--bare", str(work), str(root / "reg.git"), cwd=tmp_path, env=build_env
    )

    for key in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", path)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    async def _unwrapped(argv, **_kwargs):
        return list(argv), None

    from kiro_crew.apps import routes
    from kiro_crew.apps.registry_pipeline import checkout, indexes, manifests

    for module in (checkout, indexes, manifests, routes):
        monkeypatch.setattr(module, "wrap_argv_async", _unwrapped)
        monkeypatch.setattr(module, "cgroup_scope_argv", lambda argv: list(argv))
    # The loopback server stands in for a forge the clone-host check allows.
    monkeypatch.setattr(manifests, "is_clone_host_trusted", lambda url: True)
    monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: True)

    handler = type("_Server", (_GitWithLfsApi,), {"root": str(root), "git": [], "lfs": []})
    server = LoopbackThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/reg.git", commit, handler
    finally:
        server.shutdown()
        server.server_close()
        thread.join(FALLBACK_TIMEOUT_SECS)


def _with_userinfo(url: str) -> str:
    return url.replace("http://", "http://reader:pw@", 1)


async def _listing_fetch(kind: str, url: str, commit: str, tmp_path) -> bool:
    """Run one pre-install fetch of the registry repository; True when it read its file."""
    from kiro_crew.apps import routes
    from kiro_crew.apps.registry_pipeline import indexes, manifests

    if kind.startswith("index"):
        repo = _with_userinfo(url) if kind == "index-credentialed" else url
        entries = await indexes._fetch_external_registry_index(repo, "main")
        return bool(entries) and entries[0]["name"] == "demo"
    if kind.startswith("manifest"):
        manifest = await manifests._fetch_app_manifest(
            url,
            "main",
            "apps/demo",
            "",
            _with_userinfo(url) if kind == "manifest-credentialed" else "",
            owner_designated=True,
            commit=commit if kind == "manifest-pinned" else "",
        )
        return manifest == {"name": "demo"}
    cache_path = tmp_path / "blob-cache" / "logo.png"
    await routes._fetch_git_blob(
        url,
        "main",
        "assets/logo.png",
        cache_path,
        git_url=url,
        owner_designated=True,
        credential_target=_with_userinfo(url) if kind == "blob-credentialed" else None,
    )
    # The LFS-tracked image stays its pointer file.
    return not cache_path.exists() or cache_path.read_bytes().startswith(b"version https://")


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="real Git LFS smudge run")
@pytest.mark.parametrize(
    "kind",
    [
        "index",
        "index-credentialed",
        "manifest",
        "manifest-pinned",
        "manifest-credentialed",
        "blob",
        "blob-credentialed",
    ],
)
@pytest.mark.asyncio
async def test_a_checkout_made_before_install_sends_no_git_lfs_request(
    lfs_registry, tmp_path, kind
):
    url, commit, server = lfs_registry

    read = await _listing_fetch(kind, url, commit, tmp_path)

    assert server.lfs == []
    assert any("git-upload-pack" in p for p in server.git), server.git
    assert read


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="real Git LFS smudge run")
@pytest.mark.asyncio
async def test_an_install_checkout_still_runs_the_git_lfs_smudge(lfs_registry, tmp_path):
    from kiro_crew.apps.registry_pipeline import checkout, subprocess_env

    url, _commit, server = lfs_registry

    await checkout._git_fetch_branch(
        url,
        "main",
        tmp_path / "installed",
        [],
        clone_env=subprocess_env.minimal_env(),
        sandbox_mode="standard",
    )

    assert "POST /reg.git/info/lfs/objects/batch" in server.lfs, server.lfs
