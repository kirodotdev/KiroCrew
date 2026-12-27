"""Every git spawn the registry pipeline makes carries the hooks/fsmonitor neutralizer.

A repository the browse/install path clones can ship a ``.githooks/`` tree, and a
``core.hooksPath`` in the operator's global git config would then make git run those
hooks host-side during ``clone``/``checkout``/``pull``. The defense is a pair of
``-c`` overrides (``core.hooksPath`` pointed at :data:`os.devnull` and
``core.fsmonitor=false``) spliced in right after ``git`` on every argv the pipeline
builds. ``_git_fetch_ref`` already does this for its own spawns; this module pins the
same invariant across the five sibling spawn sites that browse anonymously:
``_fetch_app_manifest`` (manifests), ``_fetch_git_blob`` (blob proxy), the index
clone in ``_fetch_external_registry_index`` (indexes), and the ``git pull`` /
``git clone`` paths of ``_git_clone_or_pull`` (checkout). The rollback of a refused
update (``_unpoison_rejected_checkout``) is held to it too.

The check is positional: the neutralizer must sit among the leading ``-c`` option
pairs, BEFORE the subcommand token — a ``-c`` after the subcommand is not honored by
git. A negative control removes the splice from one site and confirms the assertion
goes red, so the test cannot pass vacuously.
"""

from __future__ import annotations

import asyncio
import os
import shlex
from pathlib import Path
from typing import Any

import pytest
from apps_registry_helpers import CommunicatedProc, refused_update_git_argvs
from git_maintenance_helpers import GIT_MAINTENANCE_OFF_CONFIG, git_maintenance_off_entries

from kiro_crew import platform_compat
from kiro_crew.apps import routes
from kiro_crew.apps.registry_pipeline import checkout, indexes, manifests, subprocess_env

_HOOKS_VALUE = f"core.hooksPath={os.devnull}"


class _FakeProc(CommunicatedProc):
    """Stands in for the child returned by ``create_subprocess_limited``."""

    def __init__(self, returncode: int = 1, output: bytes = b"boom") -> None:
        # Above every supported platform's pid_max, so a cleanup path that signals
        # this pid reaches no live process (a sibling pytest-xdist worker included).
        self.pid = 99_999_999_999
        self.returncode = returncode
        self._output = output

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._output, self._output

    def kill(self) -> None:  # pragma: no cover - only the timeout path calls this
        return None


def _git_subcommand_index(argv: list[str]) -> int:
    """Index of the git subcommand token: skip ``git`` and every leading ``-c KEY`` pair."""
    i = 1
    while i < len(argv) and argv[i] == "-c":
        i += 2
    return i


def _assert_neutralized(argvs: list[list[str]]) -> None:
    """Every captured git argv must carry the hooks neutralizer before its subcommand."""
    git_argvs = [a for a in argvs if a and os.path.basename(a[0]).lower() in ("git", "git.exe")]
    assert git_argvs, f"expected at least one git spawn, captured: {argvs}"
    for argv in git_argvs:
        sub = _git_subcommand_index(argv)
        leading_c = argv[1:sub]
        assert _HOOKS_VALUE in leading_c, (
            f"git argv is missing {_HOOKS_VALUE!r} among its leading -c options "
            f"(subcommand at index {sub}): {argv}"
        )


def _install_capture(monkeypatch, module, sink: list[list[str]]) -> None:
    """Patch *module*'s sandbox + spawn seams so raw argv reaches *sink* unwrapped."""

    async def _wrap(argv: list[str], **kwargs: Any) -> tuple[list[str], None]:
        return list(argv), None

    async def _spawn(*argv: str, **kwargs: Any) -> _FakeProc:
        sink.append(list(argv))
        # ``git init`` / ``git remote add`` succeed so ``_git_fetch_ref`` advances
        # far enough to spawn its network ``fetch`` too; the network op then fails
        # closed so no call site reaches a disk read of a real checkout.
        sub = _git_subcommand_index(list(argv))
        tokens = list(argv)[sub : sub + 2]
        if (
            argv
            and os.path.basename(argv[0]).lower() in ("git", "git.exe")
            and tokens[:1] in (["init"], ["remote"])
        ):
            return _FakeProc(returncode=0, output=b"")
        return _FakeProc(returncode=1)

    monkeypatch.setattr(module, "wrap_argv_async", _wrap)
    monkeypatch.setattr(module, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(module, "create_subprocess_limited", _spawn)


async def _capture_fetch_ref(monkeypatch, tmp_path: Path) -> list[list[str]]:
    """Drive ``_git_fetch_branch`` (a ``_git_fetch_ref`` wrapper) on a fresh dest."""
    sink: list[list[str]] = []
    _install_capture(monkeypatch, checkout, sink)
    monkeypatch.setattr(checkout, "_git_transport_env", lambda *a, **k: {})

    async def _rmtree(path: str | Path) -> None:
        return None

    monkeypatch.setattr(checkout, "_rmtree_force_settled", _rmtree)
    dest = tmp_path / "fetch_ref_dest"
    result = await checkout._git_fetch_branch(
        "https://github.com/acme/demo-app.git",
        "main",
        dest,
        [],
        clone_env={},
        sandbox_mode="strict",
    )
    # init + remote add succeed (fake proc), fetch fails, so the ref path bails
    # after capturing init/remote/fetch — every one a git argv.
    assert result is not None and result["ok"] is False
    return sink


async def _capture_clone_or_pull_clone(
    monkeypatch, tmp_path: Path, **clone_kwargs: Any
) -> list[list[str]]:
    """Drive the fresh-clone branch of ``_git_clone_or_pull`` (no ``.git`` present)."""
    sink: list[list[str]] = []
    _install_capture(monkeypatch, checkout, sink)
    monkeypatch.setattr(checkout, "_git_transport_env", lambda *a, **k: {})
    monkeypatch.setattr(checkout, "_context_clone_sandbox_mode", lambda url: "strict")

    monkeypatch.setattr(checkout, "is_clone_host_trusted", lambda url: True)

    async def _rmtree(path: str | Path) -> None:
        return None

    monkeypatch.setattr(checkout, "_rmtree_force_settled", _rmtree)
    dest = tmp_path / "clone_dest" / "demo-app"
    result = await checkout._git_clone_or_pull(
        "https://github.com/acme/demo-app.git", "main", dest, [], **clone_kwargs
    )
    assert result is not None and result["ok"] is False
    return sink


async def _capture_clone_or_pull_pull(monkeypatch, tmp_path: Path) -> list[list[str]]:
    """Drive the fast-forward (``git pull``) branch of ``_git_clone_or_pull``."""
    sink: list[list[str]] = []
    _install_capture(monkeypatch, checkout, sink)
    monkeypatch.setattr(checkout, "_git_transport_env", lambda *a, **k: {})
    monkeypatch.setattr(checkout, "_context_clone_sandbox_mode", lambda url: "strict")
    monkeypatch.setattr(checkout, "is_clone_host_trusted", lambda url: True)
    url = "https://github.com/acme/demo-app.git"

    async def _origin(path: Path) -> str:
        return url

    monkeypatch.setattr(checkout, "_clone_origin_url", _origin)
    monkeypatch.setattr(checkout, "_read_clone_branch", lambda path: "main")

    async def _kill(proc: Any) -> None:
        return None

    monkeypatch.setattr(checkout, "_kill_process_group", _kill)

    # The reused-checkout update path creates a throwaway transfer repo under
    # TMPDIR and removes it in a ``finally`` via this seam; really remove it so the
    # fake-spawn run leaves no residue for the session leak check.
    async def _rmtree_real(path: str | Path) -> None:
        import shutil

        shutil.rmtree(path, ignore_errors=True)

    monkeypatch.setattr(checkout, "_rmtree_force_settled", _rmtree_real)
    dest = tmp_path / "pull_dest" / "demo-app"
    (dest / ".git").mkdir(parents=True)
    result = await checkout._git_clone_or_pull(url, "main", dest, [])
    assert result is not None and result["ok"] is False
    return sink


async def _capture_manifest(monkeypatch) -> list[list[str]]:
    """Drive the anonymous throwaway clone in ``_fetch_app_manifest``."""
    sink: list[list[str]] = []
    _install_capture(monkeypatch, manifests, sink)
    # The network env flows through ``_transfer_env`` (defined in checkout and
    # shared by every sibling), so neutralize it at that single source; the sibling
    # imports no ``_git_transport_env`` name of its own to patch.
    monkeypatch.setattr(checkout, "_git_transport_env", lambda *a, **k: {})
    monkeypatch.setattr(manifests, "is_clone_host_trusted", lambda url: True)
    # No local fast path and no cache hit, so it reaches the clone.
    monkeypatch.setattr(manifests, "_read_manifest_cache", lambda entry: None)
    result = await manifests._fetch_app_manifest("https://github.com/acme/demo-app.git", "main")
    assert result is None
    return sink


async def _capture_blob(monkeypatch, tmp_path: Path) -> list[list[str]]:
    """Drive the anonymous clone in ``_fetch_git_blob`` (blob proxy)."""
    sink: list[list[str]] = []
    _install_capture(monkeypatch, routes, sink)

    # ``_fetch_git_blob`` imports ``is_clone_host_trusted`` from the registry
    # facade inside the function, so patch it at the source module.
    from kiro_crew.apps import registry as registry_facade

    monkeypatch.setattr(registry_facade, "is_clone_host_trusted", lambda url: True)
    cache_path = tmp_path / "cache" / "logo.png"
    ok = await routes._fetch_git_blob(
        "https://github.com/acme/demo-app.git",
        "main",
        "assets/logo.png",
        cache_path,
        git_url="https://github.com/acme/demo-app.git",
    )
    assert ok is False
    return sink


async def _capture_index(monkeypatch) -> list[list[str]]:
    """Drive the anonymous shallow clone in ``_fetch_external_registry_index``."""
    sink: list[list[str]] = []
    _install_capture(monkeypatch, indexes, sink)
    monkeypatch.setattr(indexes, "_context_clone_sandbox_mode", lambda url: "strict")
    # Production cleanup runs: the function's own ``mkdtemp`` scratch dir is
    # removed by its ``finally``, so the test leaves no residue under TMPDIR.
    result = await indexes._fetch_external_registry_index(
        "https://github.com/acme/apps-index.git", "main"
    )
    assert result is None
    return sink


@pytest.mark.asyncio
async def test_every_registry_git_spawn_carries_the_hooks_neutralizer(monkeypatch, tmp_path):
    captures = {
        "_fetch_external_registry_index": await _capture_index(monkeypatch),
        "_git_fetch_ref": await _capture_fetch_ref(monkeypatch, tmp_path),
        "_git_clone_or_pull(clone)": await _capture_clone_or_pull_clone(monkeypatch, tmp_path),
        "_git_clone_or_pull(pull)": await _capture_clone_or_pull_pull(monkeypatch, tmp_path),
        "_fetch_app_manifest": await _capture_manifest(monkeypatch),
        "_fetch_git_blob": await _capture_blob(monkeypatch, tmp_path),
        "_unpoison_rejected_checkout": await refused_update_git_argvs(
            monkeypatch, tmp_path / "rollback" / "demoapp", "https://github.com/acme/demo-app.git"
        ),
    }
    for site, argvs in captures.items():
        git_argvs = [a for a in argvs if a and os.path.basename(a[0]).lower() in ("git", "git.exe")]
        assert git_argvs, f"{site} captured no git spawn: {argvs}"
        _assert_neutralized(argvs)


@pytest.mark.asyncio
async def test_negative_control_removing_the_splice_makes_the_pull_site_red(monkeypatch, tmp_path):
    # Remove the neutralizer from the pull site's constant and confirm the same
    # invariant now fails — proving the assertion is load-bearing, not vacuous.
    with pytest.MonkeyPatch.context() as removed:
        removed.setattr(checkout, "_HOOKS_NEUTRALIZER_ARGV", ())
        argvs = await _capture_clone_or_pull_pull(removed, tmp_path)
    git_argvs = [a for a in argvs if a and os.path.basename(a[0]).lower() in ("git", "git.exe")]
    assert git_argvs, argvs
    with pytest.raises(AssertionError):
        _assert_neutralized(argvs)


async def _capture_fetch_branch_envs(
    monkeypatch, tmp_path: Path, **fetch_kwargs: Any
) -> list[tuple[list[str], dict[str, str]]]:
    """Drive ``_git_fetch_branch`` to success and return ``(argv, env)`` per spawn.

    The network env is what production builds from the operator's env: it must NOT
    carry the config-disabling pair, so the ``NETWORK`` marker tells the two apart.
    """
    seen: list[tuple[list[str], dict[str, str]]] = []

    async def _wrap(argv: list[str], **kwargs: Any) -> tuple[list[str], None]:
        return list(argv), None

    async def _spawn(*argv: str, **kwargs: Any) -> _FakeProc:
        seen.append((list(argv), dict(kwargs.get("env") or {})))
        return _FakeProc(returncode=0, output=b"")

    monkeypatch.setattr(checkout, "wrap_argv_async", _wrap)
    monkeypatch.setattr(checkout, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(checkout, "create_subprocess_limited", _spawn)
    # A test that sets ``IS_WINDOWS`` sends the real lookup to the Windows install
    # roots; every spawn here is faked, so name a git directly.
    monkeypatch.setattr(checkout, "_trusted_git", lambda: "/usr/bin/git")
    monkeypatch.setattr(
        checkout, "_git_transport_env", lambda target, safe, env: {**env, "NETWORK": "1"}
    )

    async def _rmtree(path: str | Path) -> None:
        return None

    monkeypatch.setattr(checkout, "_rmtree_force_settled", _rmtree)
    result = await checkout._git_fetch_branch(
        "https://github.com/acme/demo-app.git",
        "main",
        tmp_path / "dest",
        [],
        clone_env={"HOME": str(tmp_path / "gateway-home")},
        sandbox_mode="strict",
        index_originated=False,
        **fetch_kwargs,
    )
    assert result is None, result
    subcommands = [argv[_git_subcommand_index(argv)] for argv, _env in seen]
    assert "fetch" in subcommands and "checkout" in subcommands, subcommands
    for argv, env in seen:
        if env.get("NETWORK"):
            assert argv[_git_subcommand_index(argv)] == "fetch", argv
            # The network step reads none of the user's git CONFIG: system and
            # global config are disabled through these keys, independent of HOME. The
            # fetch here is owner-designated (index_originated=False), so it
            # KEEPS the gateway's HOME -- its credential store and .netrc still work;
            # an index-originated fetch would get an empty HOME instead.
            assert env.get("GIT_CONFIG_GLOBAL") == os.devnull, "network step cuts global config"
            assert env.get("GIT_CONFIG_NOSYSTEM") == "1", "network step cuts system config"
            assert env.get("GIT_TERMINAL_PROMPT") == "0", "network step never prompts"
            assert env.get("HOME") == str(tmp_path / "gateway-home"), "owner step keeps HOME"
    return seen


@pytest.mark.asyncio
async def test_prewarm_local_git_steps_run_without_system_or_global_config(monkeypatch, tmp_path):
    """With ``mask_local_git_config=True`` -- what the store-art prewarm passes -- the
    init/checkout/branch steps of ``_git_fetch_ref`` run with system and global git
    config disabled, so a ``filter.<name>.smudge`` program the operator's config
    defines cannot be selected by a repository's ``.gitattributes`` and run at
    checkout; the network fetch keeps the operator's config for its credential
    helpers. Every step is spawned here (fake procs succeed), and the env of each is
    captured beside its argv."""
    seen = await _capture_fetch_branch_envs(monkeypatch, tmp_path, mask_local_git_config=True)
    local = [(argv, env) for argv, env in seen if not env.get("NETWORK")]
    assert local, seen
    for argv, env in local:
        sub = argv[_git_subcommand_index(argv)]
        assert env.get("GIT_CONFIG_NOSYSTEM") == "1", (sub, env)
        assert env.get("GIT_CONFIG_GLOBAL") == os.devnull, (sub, env)
        assert env.get("HOME") == str(tmp_path / "gateway-home"), "the rest of the env is untouched"


@pytest.mark.asyncio
async def test_install_local_git_steps_keep_the_operator_git_config(monkeypatch, tmp_path):
    """The DEFAULT -- every install path (``_git_fetch_commit`` for a pinned install,
    ``_git_clone_or_pull``'s branch path) -- does NOT mask system/global git config on
    the local steps: the same masking disables Git LFS, so an install would check out
    pointer files instead of content. The local steps run with ``clone_env`` exactly
    as given, while the hooks/fsmonitor neutralizer still rides on every argv."""
    seen = await _capture_fetch_branch_envs(monkeypatch, tmp_path)
    local = [(argv, env) for argv, env in seen if not env.get("NETWORK")]
    assert local, seen
    for argv, env in local:
        sub = argv[_git_subcommand_index(argv)]
        assert "GIT_CONFIG_NOSYSTEM" not in env, (sub, env)
        assert "GIT_CONFIG_GLOBAL" not in env, (sub, env)
        assert env == {
            "HOME": str(tmp_path / "gateway-home"),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "safe.directory",
            "GIT_CONFIG_VALUE_0": (tmp_path / "dest").as_posix(),
        }, (sub, env)
    _assert_neutralized([argv for argv, _env in seen])


@pytest.mark.asyncio
async def test_pinned_install_local_git_steps_keep_the_operator_git_config(monkeypatch, tmp_path):
    """``_git_fetch_commit`` has no masking flag at all: a pinned install's local
    steps run with ``clone_env`` unmasked, so LFS content is checked out."""
    seen: list[tuple[list[str], dict[str, str]]] = []

    async def _wrap(argv: list[str], **kwargs: Any) -> tuple[list[str], None]:
        return list(argv), None

    async def _spawn(*argv: str, **kwargs: Any) -> _FakeProc:
        seen.append((list(argv), dict(kwargs.get("env") or {})))
        return _FakeProc(returncode=0, output=b"")

    monkeypatch.setattr(checkout, "wrap_argv_async", _wrap)
    monkeypatch.setattr(checkout, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(checkout, "create_subprocess_limited", _spawn)
    monkeypatch.setattr(
        checkout, "_git_transport_env", lambda target, safe, env: {**env, "NETWORK": "1"}
    )
    sha = "a" * 40
    monkeypatch.setattr(checkout, "_resolved_clone_commit", lambda dest: sha)

    async def _rmtree(path: str | Path) -> None:
        return None

    monkeypatch.setattr(checkout, "_rmtree_force_settled", _rmtree)
    result = await checkout._git_fetch_commit(
        "https://github.com/acme/demo-app.git",
        sha,
        tmp_path / "dest",
        [],
        clone_env={"HOME": str(tmp_path / "gateway-home")},
        sandbox_mode="strict",
    )
    assert result is None, result
    local = [(argv, env) for argv, env in seen if not env.get("NETWORK")]
    assert any(argv[_git_subcommand_index(argv)] == "checkout" for argv, _env in local), seen
    for argv, env in local:
        assert env == {
            "HOME": str(tmp_path / "gateway-home"),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "safe.directory",
            "GIT_CONFIG_VALUE_0": (tmp_path / "dest").as_posix(),
        }, (argv, env)
    _assert_neutralized([argv for argv, _env in seen])


@pytest.mark.asyncio
async def test_prewarm_local_git_steps_carry_longpaths_on_windows(monkeypatch, tmp_path):
    """Masking system and global config drops a user's ``core.longpaths=true``, so on
    Windows the prewarm's local steps carry it at command scope instead: a checkout of
    a path past 260 characters would otherwise fail with "Filename too long"."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    seen = await _capture_fetch_branch_envs(monkeypatch, tmp_path, mask_local_git_config=True)
    local = [env for _argv, env in seen if not env.get("NETWORK")]
    assert local, seen
    for env in local:
        assert _command_config(env) == [
            ("core.longpaths", "true"),
            ("safe.directory", (tmp_path / "dest").as_posix()),
        ], env
        assert env.get("GIT_CONFIG_NOSYSTEM") == "1", env


@pytest.mark.asyncio
async def test_prewarm_local_git_steps_carry_no_longpaths_off_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    seen = await _capture_fetch_branch_envs(monkeypatch, tmp_path, mask_local_git_config=True)
    for _argv, env in seen:
        assert ("core.longpaths", "true") not in _command_config(env), env
        if not env.get("NETWORK"):
            assert _command_config(env) == [
                ("safe.directory", (tmp_path / "dest").as_posix())
            ], env


def _command_config(env: dict[str, str]) -> list[tuple[str, str]]:
    count = int(env.get("GIT_CONFIG_COUNT") or 0)
    return [(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"]) for i in range(count)]


def test_anonymous_git_env_appends_longpaths_on_windows(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    env = subprocess_env.anonymous_git_env(**git_maintenance_off_entries({}))
    assert _command_config(env) == [*GIT_MAINTENANCE_OFF_CONFIG, ("core.longpaths", "true")]
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull


def test_anonymous_git_env_carries_no_longpaths_off_windows(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert _command_config(subprocess_env.anonymous_git_env()) == []


# --- the TLS backend of the git that runs an index or gh sign-in transfer ---

#: The production question, taken before the suite's floor replaces it. ``prove.py``
#: reverts the production hunks, and this module must still be collected then.
_ask_system_tls_backend: Any = getattr(subprocess_env, "_system_tls_backend", None)
_APP_URL = "https://github.com/acme/demo-app.git"
_SCHANNEL = ("http.sslBackend", "schannel")
_LONGPATHS = ("core.longpaths", "true")


@pytest.mark.asyncio
@pytest.mark.parametrize("cert_file", ["", "/workspace/project/other-program-ca.pem"])
@pytest.mark.parametrize(
    ("windows", "url", "answer", "bundle", "added"),
    [
        (True, _APP_URL, "schannel", "", [_SCHANNEL]),
        (
            True,
            _APP_URL,
            "schannel",
            "/workspace/project/corp-ca.pem",
            [_SCHANNEL, ("http.schannelUseSSLCAInfo", "true")],
        ),
        (True, _APP_URL, "openssl", "/workspace/project/corp-ca.pem", []),
        (True, _APP_URL, "", "/workspace/project/corp-ca.pem", []),
        (True, "ssh://git@github.com/acme/demo-app.git", "schannel", "", []),
        (False, _APP_URL, "schannel", "", []),
    ],
)
async def test_an_index_transfer_gets_schannel_only_from_a_git_configured_for_it(
    monkeypatch, windows, url, answer, bundle, added, cert_file
):
    async def _answer(git_bin: str) -> str:
        assert git_bin == "/opt/test/git"
        return answer

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    monkeypatch.setattr(subprocess_env, "_system_tls_backend", _answer)
    monkeypatch.delenv("GIT_SSL_CAINFO", raising=False)
    monkeypatch.delenv("GIT_SSL_CAPATH", raising=False)
    monkeypatch.setenv("SSL_CERT_FILE", cert_file)
    if bundle:
        monkeypatch.setenv("GIT_SSL_CAINFO", bundle)
    env = await checkout._transfer_env(
        subprocess_env.anonymous_git_env(),
        url,
        url,
        owner_designated=False,
        forward_applied=[],
        git_bin="/opt/test/git",
    )
    assert _command_config(env) == [*([_LONGPATHS] if windows else []), *added]
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull


@pytest.mark.asyncio
@pytest.mark.parametrize("bundle", ["", "/workspace/project/corp-ca.pem"])
async def test_an_index_transfer_with_a_ca_directory_keeps_gits_own_backend(monkeypatch, bundle):
    asked: list[str] = []

    async def _answer(git_bin: str) -> str:
        asked.append(git_bin)
        return "schannel"

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(subprocess_env, "_system_tls_backend", _answer)
    monkeypatch.setenv("GIT_SSL_CAPATH", "/workspace/project/corp-cas")
    monkeypatch.setenv("GIT_SSL_CAINFO", bundle)
    env = await checkout._transfer_env(
        subprocess_env.anonymous_git_env(),
        _APP_URL,
        _APP_URL,
        owner_designated=False,
        forward_applied=[],
        git_bin="/opt/test/git",
    )
    assert _command_config(env) == [_LONGPATHS]
    assert asked == []


@pytest.mark.asyncio
async def test_each_index_transfer_names_the_git_it_runs(monkeypatch, tmp_path):
    named: list[str] = []

    async def _record(git_bin: str, git_url: str) -> list[tuple[str, str]]:
        named.append(git_bin)
        return []

    monkeypatch.setattr(checkout, "_index_tls_config", _record, raising=False)
    # Every site resolves its git through ``_trusted_git``, so no host git is needed.
    monkeypatch.setattr(checkout.shutil, "which", lambda name: "/opt/test/git")
    captures = [
        await _capture_fetch_ref(monkeypatch, tmp_path),
        await _capture_clone_or_pull_clone(monkeypatch, tmp_path, index_originated=True),
        await _capture_manifest(monkeypatch),
        await _capture_blob(monkeypatch, tmp_path),
    ]
    assert named == [os.path.abspath("/opt/test/git")] * 4
    assert named == [argvs[-1][0] for argvs in captures], captures


@pytest.mark.asyncio
async def test_the_gh_sign_in_transfer_names_the_git_it_runs(monkeypatch, tmp_path):
    from kiro_crew import gh_keyring_handoff

    named: list[str] = []

    async def _record(git_bin: str, git_url: str) -> list[tuple[str, str]]:
        named.append(git_bin)
        return []

    monkeypatch.setattr(checkout, "_index_tls_config", _record, raising=False)
    monkeypatch.setattr(checkout, "_resolve_gh_git", lambda: "/opt/gh/git")
    monkeypatch.setattr(gh_keyring_handoff, "gh_keyring_token_env", lambda host, env: {})
    # ``_gh_credential_env`` needs an absolute path; one with no drive is not on Windows.
    await _capture_fetch_branch_envs(monkeypatch, tmp_path, gh_path=str(tmp_path / "gh.exe"))
    assert named == ["/opt/gh/git"]


@pytest.mark.asyncio
async def test_the_gh_sign_in_transfer_gets_schannel_before_its_helper(monkeypatch, tmp_path):
    from kiro_crew import gh_keyring_handoff

    async def _answer(git_bin: str) -> str:
        return "schannel" if git_bin == "/opt/gh/git" else ""

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(subprocess_env, "_system_tls_backend", _answer)
    monkeypatch.delenv("GIT_SSL_CAINFO", raising=False)
    monkeypatch.delenv("GIT_SSL_CAPATH", raising=False)
    monkeypatch.setattr(checkout, "_resolve_gh_git", lambda: "/opt/gh/git")
    monkeypatch.setattr(gh_keyring_handoff, "gh_keyring_token_env", lambda host, env: {})
    gh = str(tmp_path / "gh.exe")
    seen = await _capture_fetch_branch_envs(monkeypatch, tmp_path, gh_path=gh)
    [env] = [env for _argv, env in seen if env.get("NETWORK")]
    assert _command_config(env) == [
        _SCHANNEL,
        ("credential.helper", ""),
        ("credential.helper", f"!{shlex.quote(gh)} auth git-credential"),
        ("safe.directory", (tmp_path / "dest").as_posix()),
    ]
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_ALLOW_PROTOCOL"] == "https"


def _fake_backend_question(monkeypatch, spawn) -> list[dict[str, Any]]:
    """Route the question's sandbox wrap and spawn to fakes; return the wrap's kwargs."""
    wraps: list[dict[str, Any]] = []

    async def _wrap(argv: list[str], **kwargs: Any) -> tuple[list[str], None]:
        wraps.append(kwargs)
        return ["sandbox", *argv], None

    monkeypatch.setattr(subprocess_env, "wrap_argv_async", _wrap)
    monkeypatch.setattr(subprocess_env, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(subprocess_env, "create_subprocess_limited", spawn)
    return wraps


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("returncode", "output", "answer"),
    [(0, b"schannel\r\n", "schannel"), (0, b"openssl\n", "openssl"), (1, b"", "")],
)
async def test_the_backend_question_runs_masked_in_the_strict_sandbox(
    monkeypatch, returncode, output, answer
):
    seen: list[tuple[tuple[str, ...], dict[str, str]]] = []

    async def _spawn(*argv: str, **kwargs: Any) -> _FakeProc:
        seen.append((argv, kwargs["env"]))
        return _FakeProc(returncode=returncode, output=output)

    wraps = _fake_backend_question(monkeypatch, _spawn)
    assert await _ask_system_tls_backend("/opt/test/git") == answer
    [(argv, env)] = seen
    assert argv == (
        *("sandbox", "/opt/test/git", "config"),
        *("--system", "--includes", "--get", "http.sslBackend"),
    )
    assert env == subprocess_env.anonymous_git_env()
    assert [kwargs["mode"] for kwargs in wraps] == ["strict"]


@pytest.mark.asyncio
async def test_a_backend_question_that_cannot_start_has_no_answer(monkeypatch):
    async def _spawn(*argv: str, **kwargs: Any) -> _FakeProc:
        raise OSError("refused by the test")

    _fake_backend_question(monkeypatch, _spawn)
    assert await _ask_system_tls_backend("/opt/test/git") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [asyncio.TimeoutError, asyncio.CancelledError])
async def test_an_unfinished_backend_question_is_killed(monkeypatch, error):
    class _Stuck(_FakeProc):
        async def communicate(self) -> tuple[bytes, bytes]:
            raise error

    stuck = _Stuck()
    killed: list[_FakeProc] = []

    async def _spawn(*argv: str, **kwargs: Any) -> _FakeProc:
        return stuck

    async def _kill(proc: _FakeProc) -> None:
        killed.append(proc)

    _fake_backend_question(monkeypatch, _spawn)
    monkeypatch.setattr(platform_compat, "kill_and_reap", _kill)
    if error is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            await _ask_system_tls_backend("/opt/test/git")
    else:
        assert await _ask_system_tls_backend("/opt/test/git") == ""
    assert killed == [stuck]
