"""Registry/app git fetches isolate the network TRANSFER, not the local step.

Every path that starts a git network transfer for a registry/app repo runs a
validated absolute git with the user's git config out of scope for the TRANSFER
(empty temp HOME/XDG, system and global config off, ``-c http.followRedirects=false``),
so a user ``http.<url>.followRedirects``, ``url.<x>.insteadOf``, ``includeIf`` or
``credential.helper`` cannot redirect or re-authenticate the transfer. The LOCAL
step (checkout, ``merge --ff-only``, the LFS/filter smudge) runs under the normal
env, so an owner's LFS and filter drivers still materialise real content. A reused
checkout is never fetched into: the update moves it aside and clones the exact
checked URL into a fresh directory, so its own ``.git/config`` never reaches the
network and no object from any scratch repository enters the app checkout. An
OWNER-designated transfer re-injects a vetted subset of the user's config
(credential helpers + TLS CA), never followRedirects/insteadOf; an index-originated
transfer gets no subset.

Each test drives one fetch path against loopback servers and asserts the planted
redirect/insteadOf has no effect. These are red on origin/main, where the fetch
reads the user's global config and follows the redirect.
"""

from __future__ import annotations

import http.server
import os
import shlex
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading

import pytest
from apps_registry_helpers import _catalog_absent  # noqa: F401 - fixture
from apps_registry_helpers import _explicit_registry_execution_admission  # noqa: F401 - fixture
from apps_registry_helpers import unsandboxed_spawn  # noqa: F401 - fixture
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew.apps import git_install, registry
from kiro_crew.apps import routes as routes_mod
from kiro_crew.apps import routes_art as routes_art_mod
from kiro_crew.apps.registry_pipeline import checkout, indexes, manifests
from kiro_crew.apps.registry_pipeline.checkout import _HOOKS_NEUTRALIZER_ARGV, _trusted_git
from kiro_crew.apps.registry_pipeline.subprocess_env import anonymous_git_env, minimal_env
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# The tests gate on and use the same executable the registry spawns run.
_GIT = _trusted_git() or ""

pytestmark = pytest.mark.skipif(not _GIT, reason="needs a git executable")


class _LoopbackServer(http.server.ThreadingHTTPServer):
    def server_bind(self):
        # ``HTTPServer.server_bind`` looks the host name up, which can stall on macOS
        # while the socket is bound but not listening; these tests reach the server
        # by address only.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port


class _Recorder(http.server.BaseHTTPRequestHandler):
    status = 404
    location = ""
    paths: list[str]

    def do_GET(self):  # noqa: N802 - http.server API
        self.paths.append(self.path)
        self.send_response(self.status)
        if self.location:
            # A fixed target: the tests only count the requests it receives.
            self.send_header("Location", self.location + "/redirected")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def redirecting(monkeypatch):
    """``(first_repo, first_paths, second_url, second_paths)``; first 302s to second."""
    for key in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
    servers = []

    def serve(status, location=""):
        handler = type("_H", (_Recorder,), {"status": status, "location": location, "paths": []})
        server = _LoopbackServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}", handler.paths

    second, second_paths = serve(404)
    first, first_paths = serve(302, second)
    yield f"{first}/owner/demo.git", first_paths, second, second_paths
    for server in servers:
        server.shutdown()


class _Planted:
    def __init__(self, helper_ran):
        self.helper_ran = helper_ran

    @property
    def helper_called(self) -> bool:
        return self.helper_ran.exists()


@pytest.fixture
def planted(monkeypatch, tmp_path, redirecting):
    """Plant a user ``~/.gitconfig`` that enables redirects, rewrites the first host
    to the SECOND via ``insteadOf``, and names a recording ``credential.helper``.

    On this head none of it reaches the TRANSFER; on origin/main the owner fetch
    reads it and reaches the second host.
    """
    first_repo, _fp, second_url, _sp = redirecting
    first_base = first_repo.rsplit("/owner/demo.git", 1)[0]

    helper_ran = tmp_path / "helper-ran"
    helper = tmp_path / "cred-helper.sh"
    helper.write_text(f'#!/bin/sh\necho ran >> "{helper_ran}"\nexit 1\n', encoding="utf-8")
    helper.chmod(0o755)
    include = tmp_path / "evil-include.cfg"
    include.write_text(f'[http "{first_base}/"]\n\tfollowRedirects = true\n', encoding="utf-8")

    home = tmp_path / "planted-home"
    (home / ".config").mkdir(parents=True)
    (home / ".gitconfig").write_text(
        f'[http "{first_base}/"]\n\tfollowRedirects = true\n'
        f'[url "{second_url}/"]\n\tinsteadOf = "{first_base}/"\n'
        f"[credential]\n\thelper = {shlex.quote(str(helper))}\n"
        f'[includeIf "gitdir:/"]\n\tpath = {include}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    return _Planted(helper_ran)


def _git(*args, cwd=None, env=None):
    subprocess.run([_GIT, *args], cwd=cwd, env=env, timeout=FALLBACK_TIMEOUT_SECS, check=True)


def _bare_env():
    env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "PATH": os.environ["PATH"]}
    env.update(git_maintenance_off_entries(env))
    return env


def _seed_upstream(tmp_path, name="up"):
    """A real git upstream served over file:// with one commit of app.json."""
    up = tmp_path / name
    up.mkdir()
    env = {
        **_bare_env(),
        "GIT_AUTHOR_NAME": "a",
        "GIT_AUTHOR_EMAIL": "a@b",
        "GIT_COMMITTER_NAME": "a",
        "GIT_COMMITTER_EMAIL": "a@b",
    }
    _git("init", "-q", "-b", "main", str(up), env=env)
    (up / "app.json").write_text('{"name":"demo","version":"1"}', encoding="utf-8")
    _git("-C", str(up), "add", ".", env=env)
    _git("-C", str(up), "commit", "-q", "-m", "c1", env=env)
    return up, env


def _passthrough_sandbox(monkeypatch, module):
    async def _passthrough(argv, **_kw):
        return argv, None

    monkeypatch.setattr(module, "wrap_argv_async", _passthrough)
    monkeypatch.setattr(module, "cgroup_scope_argv", lambda argv: argv)


# --- per fetch path: a planted redirect/insteadOf has no effect on the transfer ---


@pytest.mark.asyncio
async def test_a_pinned_commit_fetch_reads_no_user_config(redirecting, planted, tmp_path):
    first_repo, _fp, _s, second_paths = redirecting
    result = await checkout._git_fetch_commit(
        first_repo, "a" * 40, tmp_path / "dest", [], clone_env=minimal_env(), sandbox_mode="strict"
    )
    assert result is not None and result["ok"] is False
    assert second_paths == []


@pytest.mark.asyncio
async def test_an_isolate_transport_branch_fetch_reads_no_user_config(
    redirecting, planted, tmp_path
):
    first_repo, _fp, _s, second_paths = redirecting
    scheme, _, rest = first_repo.partition("://")
    cred_url = f"{scheme}://user:tok@{rest}"
    result = await checkout._git_fetch_branch(
        first_repo,
        "main",
        tmp_path / "dest",
        [],
        credential_target=cred_url,
        clone_env=minimal_env(),
        sandbox_mode="strict",
    )
    assert result is not None and result["ok"] is False
    assert second_paths == []


@pytest.mark.asyncio
async def test_the_store_art_prewarm_branch_fetch_reads_no_user_config(
    redirecting, planted, tmp_path
):
    first_repo, _fp, _s, second_paths = redirecting
    result = await checkout._git_fetch_branch(
        first_repo,
        "main",
        tmp_path / "dest",
        [],
        clone_env=minimal_env(),
        sandbox_mode="strict",
        mask_local_git_config=True,
        forward_ssh_auth_sock=True,
    )
    assert result is not None and result["ok"] is False
    assert second_paths == []


@pytest.mark.asyncio
async def test_the_install_clone_reads_no_user_config(redirecting, planted, monkeypatch, tmp_path):
    first_repo, _fp, _s, second_paths = redirecting
    monkeypatch.setattr(checkout, "is_clone_host_trusted", lambda url: True, raising=False)
    result = await registry._git_clone_or_pull(
        first_repo, "main", tmp_path / "demo", [], index_originated=True
    )
    assert result is not None and result["ok"] is False
    assert second_paths == []


@pytest.mark.asyncio
async def test_the_reused_checkout_pull_reads_no_config_it_did_not_write(
    redirecting, planted, monkeypatch, tmp_path
):
    first_repo, _fp, _s, second_paths = redirecting
    dest = tmp_path / "demo"
    dest.mkdir()
    _git("init", "-q", "-b", "main", str(dest), env=_bare_env())
    _git("-C", str(dest), "config", "user.email", "x@example.com", env=_bare_env())
    _git("-C", str(dest), "config", "user.name", "x", env=_bare_env())
    _git("-C", str(dest), "commit", "-q", "--allow-empty", "-m", "seed", env=_bare_env())
    _git("-C", str(dest), "remote", "add", "origin", first_repo, env=_bare_env())
    base = first_repo.rsplit("/owner/demo.git", 1)[0]
    with open(dest / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write(f'[http "{base}/"]\n\tfollowRedirects = true\n')
    monkeypatch.setattr(checkout, "is_clone_host_trusted", lambda url: True, raising=False)
    result = await registry._git_clone_or_pull(first_repo, "main", dest, [], index_originated=True)
    assert result is not None and result["ok"] is False
    assert second_paths == []


@pytest.mark.asyncio
async def test_a_reused_update_reclones_the_checked_url_only(redirecting, monkeypatch, tmp_path):
    """The reused-checkout update clones the exact checked URL into a fresh
    directory. A ``url.<x>.insteadOf`` planted in the old checkout's own config,
    aimed at the checked URL, is never read, so the planted target gets zero
    requests; the update lands, the old tree is kept aside for the caller, and the
    new checkout borrows no objects from any other repository."""
    _first, _fp, second_url, second_paths = redirecting
    monkeypatch.setattr(checkout, "is_clone_host_trusted", lambda u: True, raising=False)
    up, env = _seed_upstream(tmp_path)
    url = f"file://{up}"
    dest = tmp_path / "demo"
    assert await registry._git_clone_or_pull(url, "main", dest, [], index_originated=False) is None
    _git("-C", str(dest), "config", f"url.{second_url}/.insteadOf", url, env=_bare_env())
    (up / "app.json").write_text('{"name":"demo","version":"2"}', encoding="utf-8")
    _git("-C", str(up), "add", ".", env=env)
    _git("-C", str(up), "commit", "-qm", "c2", env=env)
    aside: list = []
    assert (
        await registry._git_clone_or_pull(
            url, "main", dest, [], index_originated=False, pending_cleanup=aside
        )
        is None
    )
    assert second_paths == [], "the insteadOf target received a request"
    assert '"version":"2"' in (dest / "app.json").read_text(encoding="utf-8")
    assert not (dest / ".git" / "objects" / "info" / "alternates").exists()
    assert len(aside) == 1 and aside[0].is_dir()


@pytest.mark.asyncio
async def test_the_manifest_clone_reads_no_user_config(redirecting, planted, monkeypatch):
    first_repo, _fp, _s, second_paths = redirecting
    monkeypatch.setattr(manifests, "is_clone_host_trusted", lambda url: True)
    _passthrough_sandbox(monkeypatch, manifests)
    result = await manifests._fetch_app_manifest("owner/demo", "main", git_url=first_repo)
    assert result is None
    assert second_paths == []


@pytest.mark.asyncio
async def test_the_external_index_clone_reads_no_user_config(redirecting, planted, monkeypatch):
    first_repo, _fp, _s, second_paths = redirecting
    monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: True, raising=False)
    monkeypatch.setattr(indexes, "_context_clone_sandbox_mode", lambda url: "strict")
    _passthrough_sandbox(monkeypatch, indexes)
    result = await indexes._fetch_external_registry_index(first_repo, "main")
    assert result is None
    assert second_paths == []


@pytest.mark.asyncio
async def test_the_blob_proxy_clone_reads_no_user_config(
    redirecting, planted, monkeypatch, tmp_path
):
    first_repo, _fp, _s, second_paths = redirecting
    monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: True, raising=False)
    monkeypatch.setattr(routes_mod, "_context_clone_sandbox_mode", lambda url: "strict")
    monkeypatch.setattr(routes_mod, "_sel_credential_grant", lambda *a, **k: None)
    _passthrough_sandbox(monkeypatch, routes_art_mod)
    ok = await routes_art_mod._fetch_git_blob(
        "owner/demo",
        "main",
        "icon.png",
        tmp_path / "blob-cache",
        git_url=first_repo,
        owner_designated=True,
    )
    assert ok is False
    assert second_paths == []


# --- the local step runs under the normal env: filter/LFS smudge, SHA-256, core.* ---


@pytest.mark.asyncio
async def test_a_filter_driven_file_is_smudged_on_fresh_clone_and_update(monkeypatch, tmp_path):
    """The checkout (LOCAL step) runs the operator's smudge filter -- what Git LFS
    relies on -- because it keeps the normal env. If the checkout ran under the
    isolated transfer env the committed pointer would survive unsmudged."""
    up, env = _seed_upstream(tmp_path)
    (up / ".gitattributes").write_text("*.dat filter=demo\n", encoding="utf-8")
    (up / "f.dat").write_text("pointer\n", encoding="utf-8")
    _git("-C", str(up), "add", ".", env=env)
    _git("-C", str(up), "commit", "-q", "-m", "c2", env=env)
    # The smudge filter lives in the operator's global config (planted HOME).
    home = tmp_path / "home"
    (home / ".config").mkdir(parents=True)
    # clean is the inverse of smudge so the round-trip leaves the working tree
    # clean (as Git LFS does), or the ff update would see a dirty file.
    (home / ".gitconfig").write_text(
        '[filter "demo"]\n\tsmudge = sed s/pointer/REALCONTENT/\n'
        "\tclean = sed s/REALCONTENT/pointer/\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setattr(checkout, "is_clone_host_trusted", lambda url: True, raising=False)
    url = f"file://{up}"
    dest = tmp_path / "demo"
    assert await registry._git_clone_or_pull(url, "main", dest, [], index_originated=False) is None
    assert (dest / "f.dat").read_text(encoding="utf-8").strip() == "REALCONTENT"
    # update: new filtered content upstream, re-cloned update smudges too.
    (up / "f.dat").write_text("pointer-two\n", encoding="utf-8")
    _git("-C", str(up), "commit", "-qam", "c3", env=env)
    assert await registry._git_clone_or_pull(url, "main", dest, [], index_originated=False) is None
    assert "REALCONTENT" in (dest / "f.dat").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_sha256_checkout_updates(monkeypatch, tmp_path):
    """A SHA-256 object-format checkout updates through the fresh re-clone."""
    up = tmp_path / "up"
    up.mkdir()
    env = {
        **_bare_env(),
        "GIT_AUTHOR_NAME": "a",
        "GIT_AUTHOR_EMAIL": "a@b",
        "GIT_COMMITTER_NAME": "a",
        "GIT_COMMITTER_EMAIL": "a@b",
    }
    _git("init", "-q", "-b", "main", "--object-format=sha256", str(up), env=env)
    (up / "app.json").write_text("1", encoding="utf-8")
    _git("-C", str(up), "add", ".", env=env)
    _git("-C", str(up), "commit", "-q", "-m", "c1", env=env)
    monkeypatch.setattr(checkout, "is_clone_host_trusted", lambda url: True, raising=False)
    url = f"file://{up}"
    dest = tmp_path / "demo"
    assert await registry._git_clone_or_pull(url, "main", dest, [], index_originated=False) is None
    assert _run(dest, "rev-parse", "--show-object-format") == "sha256"
    (up / "app.json").write_text("2", encoding="utf-8")
    _git("-C", str(up), "commit", "-qam", "c2", env=env)
    assert await registry._git_clone_or_pull(url, "main", dest, [], index_originated=False) is None
    assert (dest / "app.json").read_text(encoding="utf-8") == "2"


def _run(repo, *args):
    return subprocess.run(
        [_GIT, "-C", str(repo), *args],
        capture_output=True,
        env=_bare_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
        **UTF8_TEXT,
    ).stdout.strip()


# --- owner-designated keeps the credential helper; index-originated gets no subset ---


@pytest.fixture
def auth_demand(monkeypatch):
    """A loopback server that answers 401 so git invokes a credential helper."""
    for key in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(key, raising=False)

    class _H(http.server.BaseHTTPRequestHandler):
        paths: list[str] = []

        def do_GET(self):  # noqa: N802
            type(self).paths.append(self.path)
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="x"')
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = _LoopbackServer(("127.0.0.1", 0), _H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/owner/demo.git"
    yield url
    server.shutdown()


def _plant_helper_config(monkeypatch, tmp_path, second_url=""):
    home = tmp_path / "home"
    (home / ".config").mkdir(parents=True)
    helper_ran = tmp_path / "helper-ran"
    helper = tmp_path / "helper.sh"
    helper.write_text(f'#!/bin/sh\necho ran >> "{helper_ran}"\nexit 1\n', encoding="utf-8")
    helper.chmod(0o755)
    cfg = f"[credential]\n\thelper = {shlex.quote(str(helper))}\n"
    if second_url:
        cfg += f'[http "{second_url}/"]\n\tfollowRedirects = true\n'
    (home / ".gitconfig").write_text(cfg, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    return helper_ran


@pytest.mark.skipif(
    sys.platform == "win32", reason="the planted credential helper is a /bin/sh script"
)
@pytest.mark.asyncio
async def test_owner_designated_fetch_keeps_the_credential_helper(
    auth_demand, monkeypatch, tmp_path
):
    helper_ran = _plant_helper_config(monkeypatch, tmp_path, second_url=auth_demand)
    monkeypatch.setattr(checkout, "is_clone_host_trusted", lambda url: True, raising=False)
    # The owner config read uses the system-folder git; pin it to the test's git so
    # a host whose git is only on PATH runs the same read.
    monkeypatch.setattr(checkout.platform_compat, "trusted_git_bin", lambda: _GIT)
    await registry._git_clone_or_pull(
        auth_demand, "main", tmp_path / "demo", [], index_originated=False
    )
    # Owner-designated: the operator's credential.helper is re-injected, so the 401
    # makes git invoke it. The planted followRedirects had no effect on the transfer.
    assert helper_ran.exists(), "owner credential.helper was not invoked"


@pytest.mark.asyncio
async def test_index_originated_fetch_never_calls_the_helper(auth_demand, monkeypatch, tmp_path):
    helper_ran = _plant_helper_config(monkeypatch, tmp_path)
    monkeypatch.setattr(checkout, "is_clone_host_trusted", lambda url: True, raising=False)
    await registry._git_clone_or_pull(
        auth_demand, "main", tmp_path / "demo", [], index_originated=True
    )
    assert not helper_ran.exists(), "index-originated fetch invoked a user credential helper"


@pytest.fixture
def auth_recorder(monkeypatch):
    """A loopback 401 server that records the ``Authorization`` header of each request."""
    for key in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(key, raising=False)

    class _H(http.server.BaseHTTPRequestHandler):
        auths: list[str | None] = []

        def do_GET(self):  # noqa: N802
            type(self).auths.append(self.headers.get("Authorization"))
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="x"')
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = _LoopbackServer(("127.0.0.1", 0), _H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/owner/demo.git"
    yield url, _H.auths
    server.shutdown()


def _plant_store_credentials(monkeypatch, tmp_path, url):
    """Plant ``credential.helper=store`` and a ``~/.git-credentials`` for *url*'s host."""
    home = tmp_path / "home"
    (home / ".config").mkdir(parents=True)
    (home / ".gitconfig").write_text("[credential]\n\thelper = store\n", encoding="utf-8")
    host_port = url.partition("://")[2].split("/", 1)[0]
    (home / ".git-credentials").write_text(f"http://user:pw@{host_port}\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))


@pytest.mark.skipif(
    sys.platform == "win32", reason="the planted credential helper is a /bin/sh script"
)
@pytest.mark.parametrize("index_originated", [False, True], ids=["owner", "index"])
@pytest.mark.asyncio
async def test_credential_store_is_read_only_for_an_owner_designated_transfer(
    auth_recorder, monkeypatch, tmp_path, index_originated
):
    """``credential.helper=store`` reads ``~/.git-credentials`` from HOME. The owner
    transfer keeps the real HOME so the store authenticates; the index transfer gets
    an empty HOME, so the store has nothing and no credential is ever sent.

    The sandbox is passed through: an https fetch runs in the strict tier, which
    hides ``~/.git-credentials`` from the child on any host with a sandbox backend
    (always on macOS). This test pins the HOME and config posture of the transfer
    env; the tier's file masking is covered by the sandbox tests."""
    url, auths = auth_recorder
    _passthrough_sandbox(monkeypatch, checkout)
    _plant_store_credentials(monkeypatch, tmp_path, url)
    monkeypatch.setattr(checkout, "is_clone_host_trusted", lambda u: True, raising=False)
    monkeypatch.setattr(checkout.platform_compat, "trusted_git_bin", lambda: _GIT)
    await registry._git_clone_or_pull(
        url, "main", tmp_path / "demo", [], index_originated=index_originated
    )
    sent = [a for a in auths if a and a.lower().startswith("basic ")]
    if index_originated:
        assert not sent, "index-originated transfer read the owner's credential store"
    else:
        assert sent, "owner-designated transfer did not authenticate from credential.helper=store"


@pytest.mark.skipif(
    sys.platform == "win32", reason="the planted credential helper is a /bin/sh script"
)
@pytest.mark.parametrize("index_originated", [False, True], ids=["owner", "index"])
@pytest.mark.asyncio
async def test_a_url_scoped_helper_gets_its_credential_store_setting(
    auth_recorder, monkeypatch, tmp_path, index_originated
):
    """A Git Credential Manager style setup: a URL-scoped ``credential.<url>.helper``
    that answers only when it can read ``credential.credentialStore``. The owner
    transfer carries both keys, so the helper signs in; the index transfer carries
    neither, so no credential is ever sent. The sandbox is passed through for the
    reason given in the credential store test above."""
    url, auths = auth_recorder
    _passthrough_sandbox(monkeypatch, checkout)
    home = tmp_path / "home"
    (home / ".config").mkdir(parents=True)
    helper = tmp_path / "gcm-like.sh"
    store_read = f"{shlex.quote(_GIT)} config --get credential.credentialStore"
    helper.write_text(
        "#!/bin/sh\n"
        '[ "$1" = get ] || exit 0\n'
        f'[ "$({store_read})" = plaintext ] || exit 0\n'
        "printf 'username=user\\npassword=pw\\n'\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)
    origin = url.split("/owner/", 1)[0]
    (home / ".gitconfig").write_text(
        "[credential]\n\tcredentialStore = plaintext\n"
        f'[credential "{origin}"]\n\thelper = {shlex.quote(str(helper))}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setattr(checkout, "is_clone_host_trusted", lambda u: True, raising=False)
    monkeypatch.setattr(checkout.platform_compat, "trusted_git_bin", lambda: _GIT)
    await registry._git_clone_or_pull(
        url, "main", tmp_path / "demo", [], index_originated=index_originated
    )
    sent = [a for a in auths if a and a.lower().startswith("basic ")]
    if index_originated:
        assert not sent, "index-originated transfer ran the owner's credential helper"
    else:
        assert sent, "owner transfer did not pass credential.credentialStore to its helper"


# --- gh config dir, trusted git, CLI parity ---


def test_an_explicit_gh_config_dir_survives(monkeypatch):
    from kiro_crew.apps.registry_pipeline import gh_credential

    monkeypatch.setenv("GH_CONFIG_DIR", "/explicit/gh/dir")
    env = gh_credential._gh_credential_env(
        {"GIT_CONFIG_COUNT": "0"}, shutil.which("sh") or "/bin/sh"
    )
    # _gh_credential_env forwards an explicit GH_CONFIG_DIR; run() only defaults it
    # when absent, so an operator's explicit dir is never overwritten.
    assert env.get("GH_CONFIG_DIR") == "/explicit/gh/dir"


def test_the_trusted_git_is_absolute(monkeypatch):

    resolved = _trusted_git()
    assert os.path.isabs(resolved) and os.path.basename(resolved).lower() in ("git", "git.exe")


def test_the_registry_git_is_the_one_on_path_and_none_refuses(monkeypatch):
    from kiro_crew.apps.registry_pipeline import checkout

    monkeypatch.setattr(checkout.shutil, "which", lambda name: "/opt/scoop/git")
    assert _trusted_git() == os.path.abspath("/opt/scoop/git")
    monkeypatch.setattr(checkout.shutil, "which", lambda name: None)
    monkeypatch.setattr(checkout, "per_user_git", lambda: None)
    assert _trusted_git() == ""


def test_a_git_found_through_a_relative_path_entry_is_made_absolute(monkeypatch, tmp_path):
    """A relative ``PATH`` entry must not leave a relative git: the local checkout
    runs with the new checkout as its working directory."""
    from kiro_crew.apps.registry_pipeline import checkout

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(checkout.shutil, "which", lambda name: os.path.join("bin", "git"))
    assert _trusted_git() == str(tmp_path / "bin" / "git")


@pytest.mark.asyncio
async def test_the_owner_config_read_never_runs_a_git_found_on_path(monkeypatch):
    from kiro_crew.apps.registry_pipeline import checkout

    seen: list[str] = []
    monkeypatch.setattr(checkout.platform_compat, "trusted_git_bin", lambda: None)
    monkeypatch.setattr(checkout.shutil, "which", lambda name: "/home/u/.local/bin/git")
    monkeypatch.setattr(
        checkout,
        "_read_owner_transfer_config",
        lambda git_bin, env, url, **_kw: seen.append(git_bin) or [],
    )

    async def _step(env, url, *, forward_applied):
        return env

    monkeypatch.setattr(checkout, "_git_network_step_env", _step)
    await checkout._transfer_env(
        {}, "https://h/o/r.git", "https://h/o/r.git", owner_designated=True, forward_applied=[]
    )
    assert seen == [""]


def _ls_remote(config_argv, url, cwd):
    return subprocess.run(
        [_GIT, *config_argv, "ls-remote", url],
        capture_output=True,
        env=anonymous_git_env(),
        cwd=cwd,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def test_the_registry_argv_does_not_follow_a_redirect(redirecting, tmp_path):
    first_repo, first_paths, _s, second_paths = redirecting
    result = _ls_remote(_HOOKS_NEUTRALIZER_ARGV, first_repo, tmp_path)
    assert result.returncode != 0
    assert first_paths
    assert second_paths == []


def test_the_cli_install_argv_still_follows_a_redirect(redirecting, tmp_path):
    first_repo, first_paths, _s, second_paths = redirecting
    config_argv = [*git_install._git_config_argv(), "-c", "protocol.http.allow=always"]
    _ls_remote(config_argv, first_repo, tmp_path)
    assert first_paths
    assert second_paths


# --- the owner subset never re-enables a helper for an embedded credential ---


def _config_pairs(env):
    count = int(env.get("GIT_CONFIG_COUNT") or 0)
    return [(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"]) for i in range(count)]


@pytest.mark.asyncio
@pytest.mark.parametrize("embedded", [False, True])
async def test_the_owner_subset_keeps_use_http_path_and_yields_to_an_embedded_credential(
    monkeypatch, embedded
):
    """An owner-designated transfer keeps ``credential.useHttpPath`` beside the
    helper. When the URL carries its own credential, no owner ``credential.*``
    entry reaches the transfer, so the gateway's helper reset is the last word and
    the embedded token is never handed to an owner helper such as ``store``."""
    owner = [
        ("credential.helper", "store"),
        ("credential.usehttppath", "true"),
        ("http.sslCAInfo", "/etc/ca.pem"),
    ]
    monkeypatch.setattr(
        checkout, "_read_owner_transfer_config", lambda git_bin, env, url, **_kw: owner
    )
    url = "https://example.com/o/r.git"
    target = "https://user:tok@example.com/o/r.git" if embedded else url
    env = await checkout._transfer_env(
        minimal_env(), url, target, owner_designated=True, forward_applied=[]
    )
    pairs = _config_pairs(env)
    assert ("http.sslCAInfo", "/etc/ca.pem") in pairs
    if embedded:
        assert ("credential.helper", "store") not in pairs
        assert ("credential.usehttppath", "true") not in pairs
        helpers = [v for k, v in pairs if k.lower() == "credential.helper"]
        assert helpers and helpers[0] == ""
    else:
        assert ("credential.helper", "store") in pairs
        assert ("credential.usehttppath", "true") in pairs


def test_the_owner_config_read_keeps_use_http_path(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(
        "[credential]\n\thelper = store\n\tuseHttpPath = true\n"
        '[http "https://example.com/"]\n\tfollowRedirects = true\n',
        encoding="utf-8",
    )
    env = {**minimal_env(), "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    env.pop("GIT_CONFIG_GLOBAL", None)
    env.pop("GIT_CONFIG_NOSYSTEM", None)
    url = "https://example.com/o/r.git"
    keys = [k.lower() for k, _v in checkout._read_owner_transfer_config(_GIT, env, url)]
    assert "credential.helper" in keys
    assert "credential.usehttppath" in keys
    assert not any("followredirects" in k for k in keys)


def _owner_env(tmp_path, global_text, system_text=""):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(global_text, encoding="utf-8")
    system = tmp_path / "system.gitconfig"
    system.write_text(system_text, encoding="utf-8")
    env = {**minimal_env(), "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    env.pop("GIT_CONFIG_GLOBAL", None)
    env.pop("GIT_CONFIG_NOSYSTEM", None)
    env["GIT_CONFIG_SYSTEM"] = str(system)
    return env


def test_the_owner_config_read_keeps_proxy_and_wildcard_scoped_http_keys(tmp_path):
    """Git's own URL matching picks the scoped keys: a wildcard host matches one
    level, another host's key is not applied, and followRedirects never is."""
    env = _owner_env(
        tmp_path,
        "[http]\n\tproxy = http://proxy.example:3128\n"
        '[http "https://*.example.com/"]\n\tsslCAInfo = /wild.pem\n\tfollowRedirects = true\n'
        '[http "https://other.example/"]\n\tsslCert = /theirs.pem\n',
    )
    pairs = dict(checkout._read_owner_transfer_config(_GIT, env, "https://git.example.com/o/r.git"))
    assert pairs["http.proxy"] == "http://proxy.example:3128"
    assert pairs["http.sslCAInfo"] == "/wild.pem"
    assert "http.sslCert" not in pairs
    assert not any("followredirects" in k.lower() for k in pairs)


def test_a_bare_boolean_owner_key_is_read_as_true(tmp_path):
    """A bare ``sslVerify`` or ``useHttpPath`` line means true; passing it on as an
    empty value would make git read false and turn TLS verification off."""
    env = _owner_env(
        tmp_path,
        '[http "https://example.com/"]\n\tsslVerify\n[credential]\n\tuseHttpPath\n',
    )
    pairs = checkout._read_owner_transfer_config(_GIT, env, "https://example.com/o/r.git")
    assert ("http.sslVerify", "true") in pairs
    assert [v for k, v in pairs if k.lower() == "credential.usehttppath"] == ["true"]


def test_an_empty_global_proxy_overrides_the_system_proxy(tmp_path):
    env = _owner_env(
        tmp_path, "[http]\n\tproxy =\n", system_text="[http]\n\tproxy = http://sys:1\n"
    )
    pairs = checkout._read_owner_transfer_config(_GIT, env, "https://example.com/o/r.git")
    assert ("http.proxy", "") in pairs
    assert not any(v == "http://sys:1" for _k, v in pairs)


def test_a_specific_system_key_beats_a_plain_global_key(tmp_path):
    """Git matches URL-scoped keys across the system and global files together: a
    system key for this URL wins over a plain global one, as in a normal fetch."""
    env = _owner_env(
        tmp_path,
        "[http]\n\tsslVerify = false\n\tproxy = http://global:1\n",
        system_text='[http "https://example.com/"]\n\tsslVerify = true\n',
    )
    pairs = dict(checkout._read_owner_transfer_config(_GIT, env, "https://example.com/o/r.git"))
    assert pairs["http.sslVerify"] == "true"
    assert pairs["http.proxy"] == "http://global:1"


def test_a_repository_in_the_read_directory_adds_no_http_key(monkeypatch, tmp_path):
    env = _owner_env(tmp_path, "")
    planted = tmp_path / "tmp"
    planted.mkdir()
    _git("init", "-q", str(planted), env=_bare_env())
    with open(planted / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write('[http "https://example.com/"]\n\tproxy = http://planted:1\n')
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(planted))
    pairs = checkout._read_owner_transfer_config(_GIT, env, "https://example.com/o/r.git")
    assert not any("planted" in value for _key, value in pairs), pairs


@pytest.mark.asyncio
async def test_a_missing_system_git_is_reported_for_the_owner_config(monkeypatch, caplog):
    monkeypatch.setattr(checkout.platform_compat, "trusted_git_bin", lambda: None)
    with caplog.at_level("WARNING", logger=checkout.logger.name):
        await checkout._transfer_env(
            minimal_env(),
            "https://example.com/o/r.git",
            "https://example.com/o/r.git",
            owner_designated=True,
            forward_applied=[],
        )
    assert "Owner git config not applied" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("proxy", "kept"),
    [("http://proxy.example:3128", True), ("http://u:pw@proxy.example:3128", False)],
)
async def test_the_local_checkout_keeps_a_password_free_proxy_for_lfs(
    monkeypatch, tmp_path, proxy, kept
):
    """The LFS smudge in the local checkout reaches the network, so it keeps a
    password-free proxy and the CA bundle; a proxy holding a credential stays off
    that step, since a filter driver inherits the environment."""
    seen: dict = {}

    class _Proc:
        returncode = 0
        pid = 1

        async def communicate(self):
            return b"", b""

    async def _spawn(*argv, **kwargs):
        seen["env"] = kwargs.get("env")
        return _Proc()

    async def _wrap(argv, **kwargs):
        return list(argv), None

    monkeypatch.setenv("HTTPS_PROXY", proxy)
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ca.pem")
    monkeypatch.setattr(checkout, "wrap_argv_async", _wrap)
    monkeypatch.setattr(checkout, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(checkout, "create_subprocess_limited", _spawn)
    code, _out = await checkout._local_checkout(
        "/usr/bin/git", "https://example.com/o/r.git", "main", tmp_path, "strict", {}, False
    )
    assert code == 0
    assert (seen["env"].get("HTTPS_PROXY") == proxy) is kept
    assert (seen["env"].get("SSL_CERT_FILE") == "/etc/ca.pem") is kept


def test_the_owner_config_read_ignores_a_repository_planted_in_the_temp_dir(monkeypatch, tmp_path):
    """The owner subset is read from the system and global scopes only, so a
    ``.git`` planted in the directory the read runs from adds no helper."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[credential]\n\thelper = store\n", encoding="utf-8")
    planted = tmp_path / "tmp"
    planted.mkdir()
    _git("init", "-q", str(planted), env=_bare_env())
    with open(planted / ".git" / "config", "a", encoding="utf-8") as fh:
        fh.write("[credential]\n\thelper = !echo planted\n[http]\n\tsslCAInfo = /planted.pem\n")
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(planted))
    env = {**minimal_env(), "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    env.pop("GIT_CONFIG_GLOBAL", None)
    pairs = checkout._read_owner_transfer_config(_GIT, env, "https://example.com/o/r.git")
    assert ("credential.helper", "store") in pairs
    assert not any("planted" in value for _key, value in pairs), pairs


@pytest.mark.asyncio
@pytest.mark.parametrize("index_originated", [None, True, False])
async def test_a_branch_fetch_reads_the_owner_subset_only_when_told_it_is_owner_designated(
    monkeypatch, tmp_path, index_originated
):
    """``_git_fetch_branch`` defaults to index-originated, so a caller that does not
    say (an index-chosen manifest fetch, say) never gets the operator's helpers."""
    reads: list = []

    def _spy(git_bin, env, url, **_kw):
        reads.append(git_bin)
        return []

    monkeypatch.setattr(checkout, "_read_owner_transfer_config", _spy)
    up, _env = _seed_upstream(tmp_path)
    kwargs = {} if index_originated is None else {"index_originated": index_originated}
    result = await checkout._git_fetch_branch(
        f"file://{up}",
        "main",
        tmp_path / "dest",
        [],
        clone_env=anonymous_git_env(),
        sandbox_mode="strict",
        **kwargs,
    )
    assert result is None, result
    assert bool(reads) is (index_originated is False)


@pytest.mark.asyncio
@pytest.mark.parametrize(("applied", "repaired"), [(True, True), (False, False), (None, False)])
async def test_the_local_checkout_keeps_the_agent_only_when_the_wrap_kept_it(
    monkeypatch, tmp_path, applied, repaired
):
    """The LFS smudge reaches ssh through the agent, so the checkout takes the same
    live socket the transfer repaired, but only when the wrap applied the forward,
    and it copies no transfer credential or config."""
    seen: dict = {}

    class _Proc:
        returncode = 0
        pid = 1

        async def communicate(self):
            return b"", b""

    async def _spawn(*argv, **kwargs):
        seen["env"] = kwargs.get("env")
        return _Proc()

    async def _wrap(argv, **kwargs):
        out = kwargs.get("forward_ssh_auth_sock_out")
        if out is not None and applied is not None:
            out.append(applied)
        return list(argv), None

    monkeypatch.setattr(checkout, "wrap_argv_async", _wrap)
    monkeypatch.setattr(checkout, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(checkout, "create_subprocess_limited", _spawn)
    monkeypatch.setattr(checkout, "_found_agent_socket", lambda named: "/run/live/agent.sock")
    code, _out = await checkout._local_checkout(
        "/usr/bin/git",
        "git@example.com:o/r.git",
        "main",
        tmp_path,
        "strict",
        {"SSH_AUTH_SOCK": "/gone/agent.sock", "SSH_AGENT_PID": "42"},
        True,
    )
    assert code == 0
    if repaired:
        assert seen["env"]["SSH_AUTH_SOCK"] == "/run/live/agent.sock"
    else:
        assert "SSH_AUTH_SOCK" not in seen["env"]
        assert "SSH_AGENT_PID" not in seen["env"]
    assert {k: v for k, v in seen["env"].items() if k.startswith("GIT_CONFIG_")} == {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.directory",
        "GIT_CONFIG_VALUE_0": tmp_path.as_posix(),
    }
