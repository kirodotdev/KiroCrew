"""Behaviour coverage for ``kiro_crew.apps.registry``'s manifests: the manifest cache and
its garbage collection, subdirectory containment, the manifest fetch, and resolving,
merging and enriching a manifest with its install status and trust fields.
"""

from __future__ import annotations

import codecs
import json
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from apps_registry_coverage_helpers import _explicit_registry_execution_admission  # noqa: F401
from apps_registry_coverage_helpers import cache_dir_fixture  # noqa: F401
from apps_registry_coverage_helpers import _fake_sandbox, _FakeProc
from stray_line_helpers import too_deep_to_decode

from conftest import requires_symlinks
from kiro_crew.apps import registry
from kiro_crew.apps.registry_pipeline import manifests as manifests_mod

# Manifest cache


def _no_recursion(fn, *args):
    """*fn*'s result; a ``RecursionError`` fails the test instead of erroring it."""
    try:
        return fn(*args)
    except RecursionError:
        pytest.fail(f"{fn.__name__} raised RecursionError on a nested body")


class TestManifestCache:
    _DEMO = {"name": "demo", "repo": "https://github.com/o/demo.git", "branch": "main"}

    def test_missing_cache_reads_none(self, cache_dir):
        assert registry._read_manifest_cache({"name": "nope"}) is None

    def test_round_trip(self, cache_dir):
        registry._write_manifest_cache(self._DEMO, {"name": "demo", "version": "1.0.0"})
        assert registry._read_manifest_cache(self._DEMO) == {"name": "demo", "version": "1.0.0"}

    def test_stale_cache_reads_none(self, cache_dir):
        registry._write_manifest_cache(self._DEMO, {"name": "demo"})
        path = registry._manifest_cache_path(self._DEMO)
        past = time.time() - registry._MANIFEST_CACHE_TTL - 3600
        os.utime(path, (past, past))
        assert registry._read_manifest_cache(self._DEMO) is None

    def test_corrupt_cache_reads_none(self, cache_dir):
        path = registry._manifest_cache_path(self._DEMO)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("not json", encoding="utf-8")
        assert registry._read_manifest_cache(self._DEMO) is None

    def test_cache_nested_past_the_decoder_stack_reads_none(self, cache_dir):
        """Nesting deep enough to exhaust the JSON decoder's stack is one more
        malformed body: it reads as absent instead of raising RecursionError."""
        path = registry._manifest_cache_path(self._DEMO)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(too_deep_to_decode(), encoding="utf-8")
        assert _no_recursion(registry._read_manifest_cache, self._DEMO) is None

    def test_external_cache_nested_past_the_decoder_stack_reads_none(self, cache_dir):
        path = registry._external_registry_cache_path("mine")
        assert path.parent == cache_dir
        path.write_text(too_deep_to_decode(), encoding="utf-8")
        assert _no_recursion(registry._read_external_registry_cache, "mine") is None

    def test_write_failure_is_swallowed(self, cache_dir, monkeypatch):
        def _boom(path, data):
            raise OSError("disk full")

        monkeypatch.setattr(registry, "atomic_write", _boom)
        registry._write_manifest_cache(self._DEMO, {"name": "demo"})  # must not raise
        assert registry._read_manifest_cache(self._DEMO) is None

    def test_traversing_name_is_confined_to_the_cache_dir(self, cache_dir):
        path = registry._manifest_cache_path({"name": "../../escape"})
        assert path.parent == cache_dir / registry._MANIFEST_SOURCE_SUBDIR
        assert cache_dir.resolve() in path.resolve().parents

    def test_branch_change_is_a_cache_miss(self, cache_dir):
        # The cache identity folds the effective branch in, so flipping the
        # configured branch can never reuse metadata resolved from another one.
        main_row = {"name": "demo", "repo": "https://github.com/o/demo.git", "branch": "main"}
        dev_row = {"name": "demo", "repo": "https://github.com/o/demo.git", "branch": "dev"}
        assert registry._manifest_cache_path(main_row) != registry._manifest_cache_path(dev_row)
        registry._write_manifest_cache(main_row, {"name": "demo", "version": "1.0.0"})
        assert registry._read_manifest_cache(dev_row) is None
        assert registry._read_manifest_cache(main_row) is not None

    def test_same_name_different_repos_do_not_share_cache(self, cache_dir):
        one = {"name": "demo", "repo": "https://github.com/one/demo.git", "branch": "main"}
        two = {"name": "demo", "repo": "https://github.com/two/demo.git", "branch": "main"}
        assert registry._manifest_cache_path(one) != registry._manifest_cache_path(two)
        registry._write_manifest_cache(one, {"name": "demo", "description": "repo one"})
        assert registry._read_manifest_cache(two) is None

    def test_subdirectory_and_commit_pin_scope_the_identity(self, cache_dir):
        base = {"name": "demo", "repo": "https://github.com/o/demo.git", "branch": "main"}
        subdir = dict(base, subdirectory="apps/demo")
        pinned = dict(base, commit="a" * 40)
        paths = {
            registry._manifest_cache_path(base),
            registry._manifest_cache_path(subdir),
            registry._manifest_cache_path(pinned),
        }
        assert len(paths) == 3

    def test_branch_change_is_a_miss_even_under_an_unchanged_pin(self, cache_dir):
        # Non-catalog pins are data fidelity, not what the listing fetch
        # resolves — the fetch follows the BRANCH. A ref that kept only the
        # commit would hold the cache path fixed across an operator's branch
        # change, serving another branch's metadata for every pinned row.
        pin = "a" * 40
        main_row = {
            "name": "demo",
            "repo": "https://github.com/o/demo.git",
            "branch": "main",
            "commit": pin,
        }
        dev_row = dict(main_row, branch="dev")
        assert registry._manifest_cache_path(main_row) != registry._manifest_cache_path(dev_row)
        registry._write_manifest_cache(main_row, {"name": "demo", "version": "1.0.0"})
        assert registry._read_manifest_cache(dev_row) is None

    def test_credential_in_url_never_reaches_the_cache_identity(self, cache_dir):
        # Normalization strips userinfo, so the same repo with and without an
        # embedded credential is ONE cache identity and the secret is not in
        # the file name.
        plain = {"name": "demo", "gitUrl": "https://git.example.com/o/demo.git"}
        credentialed = {"name": "demo", "gitUrl": "https://user:secret@git.example.com/o/demo.git"}
        assert registry._manifest_cache_path(plain) == registry._manifest_cache_path(credentialed)
        assert "secret" not in registry._manifest_cache_path(credentialed).name

    def test_external_cache_write_failure_is_swallowed(self, cache_dir, monkeypatch):
        def _boom(path, data):
            raise OSError("disk full")

        monkeypatch.setattr(registry, "atomic_write", _boom)
        registry._write_external_registry_cache("mine", [{"name": "a"}])
        assert registry._read_external_registry_cache("mine") is None


class TestSafeCacheStem:
    def test_pure_name_is_byte_identical(self):
        assert registry._safe_cache_stem("my-app_1.0") == "my-app_1.0"

    def test_traversal_is_slugified_and_disambiguated(self):
        stem = registry._safe_cache_stem("../../config")
        assert "/" not in stem and ".." not in stem
        # Distinct originals must not collide after slugification.
        assert stem != registry._safe_cache_stem("..-..-config")

    def test_all_disallowed_characters_still_yield_a_stem(self):
        assert registry._safe_cache_stem("///").startswith("app-")


class TestExpireCacheFile:
    _DEMO = {"name": "demo", "repo": "https://github.com/o/demo.git", "branch": "main"}

    def test_backdates_instead_of_unlinking(self, cache_dir):
        registry._write_manifest_cache(self._DEMO, {"name": "demo"})
        path = registry._manifest_cache_path(self._DEMO)
        registry._expire_cache_file(path)
        assert path.is_file()  # data survives as stale fallback
        assert registry._read_manifest_cache(self._DEMO) is None

    def test_missing_file_is_a_no_op(self, cache_dir):
        absent = cache_dir / "absent.json"
        registry._expire_cache_file(absent)
        assert not absent.exists()

    def test_path_outside_the_cache_dir_is_refused(self, cache_dir, tmp_path):
        outside = tmp_path / "victim.json"
        outside.write_text("{}", encoding="utf-8")
        before = outside.stat().st_mtime
        registry._expire_cache_file(outside)
        assert outside.stat().st_mtime == before

    def test_utime_failure_is_swallowed(self, cache_dir, monkeypatch):
        registry._write_manifest_cache(self._DEMO, {"name": "demo"})

        def _boom(path, times):
            raise OSError("read-only fs")

        monkeypatch.setattr(registry.os, "utime", _boom)
        registry._expire_cache_file(registry._manifest_cache_path(self._DEMO))
        # The failed backdate leaves the entry exactly as written: present and fresh.
        assert registry._read_manifest_cache(self._DEMO) == {"name": "demo"}


class TestManifestCacheGc:
    _DEMO = {"name": "demo", "repo": "https://github.com/o/demo.git", "branch": "main"}

    def _age(self, path, extra=0):
        past = (
            time.time()
            - max(registry._MANIFEST_CACHE_TTL, registry._EXTERNAL_REGISTRY_CACHE_TTL)
            - registry._MANIFEST_CACHE_GC_GRACE
            - 3600
            - extra
        )
        os.utime(path, (past, past))

    def test_write_reclaims_orphans_past_every_ttl_plus_grace(self, cache_dir):
        # A coordinate change orphans the old file (no reader derives its path
        # again); once it is older than every TTL plus the grace window, the
        # next write sweeps it, so churned coordinates cannot grow the dir
        # without bound.
        old_row = dict(self._DEMO, branch="dead-branch")
        registry._write_manifest_cache(old_row, {"name": "demo"})
        orphan = registry._manifest_cache_path(old_row)
        self._age(orphan)
        registry._write_manifest_cache(self._DEMO, {"name": "demo"})
        assert not orphan.exists()
        assert registry._manifest_cache_path(self._DEMO).is_file()

    def test_fresh_and_recently_expired_files_survive(self, cache_dir):
        registry._write_manifest_cache(self._DEMO, {"name": "demo"})
        kept = registry._manifest_cache_path(self._DEMO)
        # A file _expire_cache_file just backdated is expired but NOT yet
        # GC-eligible: expiry preserves it on purpose.
        registry._expire_cache_file(kept)
        other = dict(self._DEMO, name="other")
        registry._write_manifest_cache(other, {"name": "other"})
        assert kept.is_file()

    def test_registry_index_caches_are_never_swept(self, cache_dir):
        index_file = cache_dir / "_registry_acme.json"
        index_file.write_text("[]", encoding="utf-8")
        self._age(index_file)
        registry._write_manifest_cache(self._DEMO, {"name": "demo"})
        assert index_file.is_file()

    def test_a_registry_prefixed_app_name_cannot_escape_the_gc(self, cache_dir):
        # _safe_cache_stem returns plain names byte-identical, so an external
        # index can name an app `_registry_evil`. The GC boundary is the
        # by-source subdirectory, not a name prefix, so such a file is
        # reclaimed like any other manifest instead of accumulating forever.
        evil = {"name": "_registry_evil", "repo": "https://github.com/o/x.git", "branch": "main"}
        registry._write_manifest_cache(evil, {"name": "_registry_evil"})
        orphan = registry._manifest_cache_path(evil)
        assert orphan.parent.name == registry._MANIFEST_SOURCE_SUBDIR
        self._age(orphan)
        registry._write_manifest_cache(self._DEMO, {"name": "demo"})
        assert not orphan.exists()

    def test_gc_errors_are_swallowed(self, cache_dir, monkeypatch):
        registry._write_manifest_cache(self._DEMO, {"name": "demo"})

        def _boom(self_path):
            raise OSError("no listdir for you")

        monkeypatch.setattr(registry.Path, "iterdir", _boom)
        assert registry._write_manifest_cache(self._DEMO, {"name": "demo", "v": 2}) is True
        assert registry._read_manifest_cache(self._DEMO) == {"name": "demo", "v": 2}


# Subdirectory containment


class TestSubdirGates:
    @pytest.mark.parametrize(
        "subdir,expected",
        [
            (None, True),
            ("", True),
            ("apps/demo", True),
            ("..", False),
            ("apps/../..", False),
            ("./apps", False),
            ("/etc", False),
            ("C:/Windows", False),
            ("apps\\demo", False),
            ("apps/\x00demo", False),
            (7, False),
            (["apps"], False),
        ],
    )
    def test_is_safe_registry_subdir(self, subdir, expected):
        assert registry._is_safe_registry_subdir(subdir) is expected

    def test_contained_join_returns_root_for_empty_subdir(self, tmp_path):
        assert registry._contained_join(tmp_path, "") == tmp_path

    def test_contained_join_resolves_inside(self, tmp_path):
        (tmp_path / "apps" / "demo").mkdir(parents=True)
        joined = registry._contained_join(tmp_path, "apps/demo")
        assert joined is not None
        assert os.path.realpath(joined) == os.path.realpath(tmp_path / "apps" / "demo")

    def test_contained_join_rejects_traversal(self, tmp_path):
        root = tmp_path / "root"
        root.mkdir()
        assert registry._contained_join(root, "../outside") is None

    @requires_symlinks
    def test_contained_join_rejects_symlink_escape(self, tmp_path):
        root = tmp_path / "root"
        root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        os.symlink(str(outside), str(root / "link"))
        assert registry._contained_join(root, "link") is None

    def test_contained_join_degrades_to_none_on_os_error(self, tmp_path, monkeypatch):
        def _boom(self, strict=False):
            raise OSError("too many levels")

        monkeypatch.setattr(Path, "resolve", _boom)
        assert registry._contained_join(tmp_path, "sub") is None

    @requires_symlinks
    def test_contained_join_degrades_to_none_on_a_symlink_loop(self, tmp_path):
        # A real loop, not a faked OSError: a self-pointing link must fail closed to
        # None, for the link and anything beneath it. On Windows non-strict resolve
        # collapses the reparse point to a contained-LOOKING path, so
        # `_contained_join` resolves strictly to make the OS raise on the loop.
        root = tmp_path / "root"
        root.mkdir()
        os.symlink("pkg", str(root / "pkg"))
        for subdir in ("pkg", "pkg/app.json"):
            assert registry._contained_join(root, subdir) is None


# Manifest fetch


def _tmp_clone_dir(monkeypatch, tmp_path, name: str = "clone") -> Path:
    """Point ``tempfile.mkdtemp`` at a directory under *tmp_path*.

    Keeps the throwaway manifest clone inside the test sandbox, so the module's
    own ``shutil.rmtree`` in its ``finally`` block leaves nothing behind.
    """
    import tempfile

    target = tmp_path / name
    target.mkdir()
    monkeypatch.setattr(tempfile, "mkdtemp", lambda *a, **k: str(target))
    return target


def _lfs_network_keys() -> dict[str, str]:
    """The password-free proxy and CA variables the local checkout keeps for LFS."""
    from kiro_crew import platform_compat
    from kiro_crew.apps.registry_pipeline.subprocess_env import _GIT_NETWORK_ENV_KEYS

    return {
        key: value
        for key, value in os.environ.items()
        if platform_compat.env_key_allowed(key, _GIT_NETWORK_ENV_KEYS)
    }


class TestFetchAppManifest:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("mark", [b"", codecs.BOM_UTF8], ids=["plain", "bom"])
    async def test_local_checkout_is_used_when_origin_and_branch_match(
        self, monkeypatch, tmp_path, mark
    ):
        src = tmp_path / "app-sources" / "demo"
        src.mkdir(parents=True)
        (src / "app.json").write_bytes(mark + json.dumps({"name": "demo"}).encode("utf-8"))
        monkeypatch.setattr(registry, "app_source_dir", lambda n: src)

        async def _origin_matches(dest, git_url):
            return True

        async def _branch_matches(dest, branch):
            return True

        monkeypatch.setattr(registry, "_clone_origin_matches", _origin_matches)
        monkeypatch.setattr(registry, "_clone_branch_matches", _branch_matches)

        # No remote: a local read that fails returns None instead of cloning.
        got = await registry._fetch_app_manifest(
            "o/demo",
            "main",
            app_name="demo",
            git_url="https://github.com/o/demo.git",
            allow_remote=False,
        )
        assert got == {"name": "demo"}

    @pytest.mark.asyncio
    async def test_corrupt_local_manifest_falls_through(self, monkeypatch, tmp_path):
        src = tmp_path / "app-sources" / "demo"
        src.mkdir(parents=True)
        (src / "app.json").write_text("not json", encoding="utf-8")
        monkeypatch.setattr(registry, "app_source_dir", lambda n: src)

        async def _true(*a, **k):
            return True

        monkeypatch.setattr(registry, "_clone_origin_matches", _true)
        monkeypatch.setattr(registry, "_clone_branch_matches", _true)
        # Not cloneable, so the fall-through path ends in None rather than a clone.
        assert (
            await registry._fetch_app_manifest(
                "o/demo", "main", app_name="demo", git_url="bare-name"
            )
            is None
        )

    @pytest.mark.asyncio
    async def test_non_cloneable_url_returns_none(self):
        assert await registry._fetch_app_manifest("bare", "main") is None

    @pytest.mark.asyncio
    async def test_untrusted_host_is_refused(self, monkeypatch):
        monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: False)
        got = await registry._fetch_app_manifest(
            "o/demo", "main", git_url="https://127.0.0.1:8443/x.git"
        )
        assert got is None

    @pytest.mark.asyncio
    async def test_failed_clone_returns_none(self, monkeypatch, tmp_path):
        monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: True)
        _tmp_clone_dir(monkeypatch, tmp_path)
        _fake_sandbox(monkeypatch, [_FakeProc(returncode=128)])
        got = await registry._fetch_app_manifest(
            "o/demo", "main", git_url="https://github.com/o/demo.git"
        )
        assert got is None

    @pytest.mark.asyncio
    async def test_missing_manifest_in_clone_returns_none(self, monkeypatch, tmp_path):
        monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: True)
        _tmp_clone_dir(monkeypatch, tmp_path)
        _fake_sandbox(monkeypatch, [_FakeProc(returncode=0)])
        got = await registry._fetch_app_manifest(
            "o/demo", "main", git_url="https://github.com/o/demo.git"
        )
        assert got is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mark", [b"", codecs.BOM_UTF8], ids=["plain", "bom"])
    async def test_successful_clone_reads_the_manifest(self, monkeypatch, tmp_path, mark):
        monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: True)
        clone = _tmp_clone_dir(monkeypatch, tmp_path)
        (clone / "app.json").write_bytes(
            mark + json.dumps({"name": "demo", "version": "2.0.0"}).encode("utf-8")
        )
        _fake_sandbox(monkeypatch, [_FakeProc(returncode=0)])
        got = await registry._fetch_app_manifest(
            "o/demo", "main", git_url="https://github.com/o/demo.git"
        )
        assert got == {"name": "demo", "version": "2.0.0"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", ['["x"]', '"str"', "7", "null"])
    async def test_a_manifest_that_is_not_an_object_reads_as_none(
        self, monkeypatch, tmp_path, body
    ):
        monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: True)
        clone = _tmp_clone_dir(monkeypatch, tmp_path)
        (clone / "app.json").write_text(body, encoding="utf-8")
        _fake_sandbox(monkeypatch, [_FakeProc(returncode=0)])
        got = await registry._fetch_app_manifest(
            "o/demo", "main", git_url="https://github.com/o/demo.git"
        )
        assert got is None

    @pytest.mark.asyncio
    async def test_a_local_manifest_that_is_not_an_object_falls_through(
        self, monkeypatch, tmp_path
    ):
        src = tmp_path / "app-sources" / "demo"
        src.mkdir(parents=True)
        (src / "app.json").write_text('["x"]', encoding="utf-8")
        monkeypatch.setattr(registry, "app_source_dir", lambda n: src)

        async def _true(*a, **k):
            return True

        monkeypatch.setattr(registry, "_clone_origin_matches", _true)
        monkeypatch.setattr(registry, "_clone_branch_matches", _true)
        assert (
            await registry._fetch_app_manifest(
                "o/demo", "main", app_name="demo", git_url="bare-name"
            )
            is None
        )

    @pytest.mark.asyncio
    async def test_subdirectory_escape_after_clone_is_refused(self, monkeypatch, tmp_path):
        monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: True)
        _tmp_clone_dir(monkeypatch, tmp_path)
        _fake_sandbox(monkeypatch, [_FakeProc(returncode=0)])
        monkeypatch.setattr(registry, "_contained_join", lambda root, sub: None)
        got = await registry._fetch_app_manifest(
            "o/demo", "main", "evil", git_url="https://github.com/o/demo.git"
        )
        assert got is None

    @pytest.mark.asyncio
    async def test_owner_designated_clone_uses_owner_credentials(self, monkeypatch, tmp_path):
        """The same-repo carve-out must flip env AND audit the grant."""
        monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: True)
        clone = _tmp_clone_dir(monkeypatch, tmp_path)
        (clone / "app.json").write_text(json.dumps({"name": "demo"}), encoding="utf-8")

        grants: list[str] = []
        monkeypatch.setattr(registry, "_sel_credential_grant", lambda op, url: grants.append(op))
        monkeypatch.setattr(registry, "_context_clone_sandbox_mode", lambda url: "standard")
        # Read no host git config: a Windows runner's system config names a
        # ``credential.helper`` that would join the owner subset.
        monkeypatch.setattr(registry, "_read_owner_transfer_config", lambda *_a, **_kw: [])
        monkeypatch.setattr(registry, "minimal_env", lambda **kw: {"SENTINEL": "owner"})

        seen_env: list[dict[str, str]] = []

        async def _spawn(*argv, **kwargs):
            seen_env.append(kwargs["env"])
            return _FakeProc(returncode=0)

        monkeypatch.setattr(registry, "wrap_argv", lambda cmd, mode="", **_kw: (list(cmd), None))
        monkeypatch.setattr(registry, "cgroup_scope_argv", lambda cmd: list(cmd))
        monkeypatch.setattr(registry, "create_subprocess_limited", _spawn)

        got = await registry._fetch_app_manifest(
            "o/demo",
            "main",
            git_url="https://github.com/o/demo.git",
            owner_designated=True,
        )
        assert got == {"name": "demo"}
        # Two spawns now: the network TRANSFER (``clone --no-checkout``) and the
        # LOCAL checkout that materialises the tree. Only the first is isolated.
        assert len(seen_env) == 2
        env = dict(seen_env[0])
        # Owner-designated keeps the REAL HOME (no isolated temp HOME/XDG overlay) so
        # a ``credential.helper=store`` or ``.netrc`` the owner configured still
        # authenticates; ``minimal_env`` carries no HOME here, so none appears. The
        # builder's env plus the network isolation and the English locale the
        # private-repo classifier reads in. The owner credential subset is empty
        # because that mocked env has no HOME, so git reads no global config.
        assert "HOME" not in env and "XDG_CONFIG_HOME" not in env
        # The plain-clone transfer env carries no safe.directory pair: it
        # creates the checkout in the temp root rather than reading an
        # existing one, so there is no ownership check to except.
        assert env == {
            **registry._git_network_env({"SENTINEL": "owner"}, "https://github.com/o/demo.git"),
            "LC_ALL": registry._GIT_CLONE_LOCALE,
        }
        # The LOCAL checkout runs under the NORMAL builder env, not the isolated
        # transfer env: the smudge/filter drivers resolve from the operator's config.
        assert seen_env[1] == registry._with_safe_directory(
            {
                "SENTINEL": "owner",
                "LC_ALL": registry._GIT_CLONE_LOCALE,
                **_lfs_network_keys(),
            },
            clone,
        )
        assert grants == ["fetch_app_manifest"]

    @pytest.mark.asyncio
    async def test_anonymous_clone_is_the_default_posture(self, monkeypatch, tmp_path):
        monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: True)
        clone = _tmp_clone_dir(monkeypatch, tmp_path)
        (clone / "app.json").write_text(json.dumps({"name": "demo"}), encoding="utf-8")
        monkeypatch.setattr(registry, "anonymous_git_env", lambda **kw: {"SENTINEL": "anon"})

        modes: list[str] = []
        seen_env: list[dict[str, str]] = []

        async def _spawn(*argv, **kwargs):
            seen_env.append(kwargs["env"])
            return _FakeProc(returncode=0)

        def _wrap(cmd, mode=""):
            modes.append(mode)
            return list(cmd), None

        monkeypatch.setattr(registry, "wrap_argv", _wrap)
        monkeypatch.setattr(registry, "cgroup_scope_argv", lambda cmd: list(cmd))
        monkeypatch.setattr(registry, "create_subprocess_limited", _spawn)

        await registry._fetch_app_manifest(
            "o/demo", "main", git_url="https://github.com/o/demo.git"
        )
        # Two spawns now: the network TRANSFER (``clone --no-checkout``) and the
        # LOCAL checkout that materialises the tree. Only the first is isolated.
        assert len(seen_env) == 2
        env = dict(seen_env[0])
        # The network spawn also runs under an isolated empty HOME/XDG so the user's
        # git config and credential helpers are out of scope; they are temp dirs.
        assert "kirocrew-git-home-" in env.pop("HOME")
        assert "kirocrew-git-xdg-" in env.pop("XDG_CONFIG_HOME")
        # The plain-clone transfer env carries no safe.directory pair: it
        # creates the checkout in the temp root rather than reading an
        # existing one, so there is no ownership check to except.
        assert env == {
            **registry._git_network_env({"SENTINEL": "anon"}, "https://github.com/o/demo.git"),
            "LC_ALL": registry._GIT_CLONE_LOCALE,
        }
        # The LOCAL checkout runs under the NORMAL (anonymous) env, not isolated.
        assert seen_env[1] == registry._with_safe_directory(
            {
                "SENTINEL": "anon",
                "LC_ALL": registry._GIT_CLONE_LOCALE,
                **_lfs_network_keys(),
            },
            clone,
        )
        # Both the network transfer and the local checkout are wrapped strict for
        # an anonymous fetch (the default posture).
        assert modes == ["strict", "strict"]


# Manifest resolution / merge / enrichment


class TestResolveManifest:
    @pytest.mark.asyncio
    async def test_entry_without_url_is_returned_unchanged(self):
        entry = {"name": "demo"}
        assert await registry._resolve_manifest(entry) is entry

    @pytest.mark.asyncio
    async def test_cached_manifest_short_circuits_the_fetch(self, monkeypatch):
        monkeypatch.setattr(
            registry, "_read_manifest_cache", lambda entry: {"description": "cached"}
        )

        async def _never(*a, **k):
            raise AssertionError("fetch must not run when a fresh cache exists")

        monkeypatch.setattr(registry, "_fetch_app_manifest", _never)
        got = await registry._resolve_manifest(
            {"name": "demo", "gitUrl": "https://github.com/o/demo.git"}
        )
        assert got["description"] == "cached"

    @pytest.mark.asyncio
    async def test_fetched_manifest_is_cached_and_merged(self, monkeypatch):
        monkeypatch.setattr(registry, "_read_manifest_cache", lambda entry: None)
        monkeypatch.setattr(registry, "_is_owner_designated_repo", lambda entry: False)
        written: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            registry,
            "_write_manifest_cache",
            lambda entry, data: written.append((entry["name"], data)),
        )

        async def _fetch(*a, **k):
            return {"description": "fresh"}

        monkeypatch.setattr(registry, "_fetch_app_manifest", _fetch)
        got = await registry._resolve_manifest(
            {"name": "demo", "gitUrl": "https://github.com/o/demo.git"}
        )
        assert got["description"] == "fresh"
        assert written == [("demo", {"description": "fresh"})]

    @pytest.mark.asyncio
    async def test_unavailable_manifest_leaves_a_minimal_row(self, monkeypatch):
        monkeypatch.setattr(registry, "_read_manifest_cache", lambda entry: None)
        monkeypatch.setattr(registry, "_is_owner_designated_repo", lambda entry: False)

        async def _fetch(*a, **k):
            return None

        monkeypatch.setattr(registry, "_fetch_app_manifest", _fetch)
        entry = {"name": "demo", "gitUrl": "https://github.com/o/demo.git"}
        assert await registry._resolve_manifest(entry) == entry

    @pytest.mark.asyncio
    async def test_failed_fetch_never_attaches_another_sources_manifest(
        self, cache_dir, monkeypatch
    ):
        # A manifest cached for branch `main` must not be attached to the same
        # app configured for branch `dev` when the dev fetch fails: the row
        # comes back minimal, never wearing another branch's metadata.
        main_row = {"name": "demo", "gitUrl": "https://github.com/o/demo.git", "branch": "main"}
        registry._write_manifest_cache(main_row, {"description": "from main", "version": "9.9.9"})
        monkeypatch.setattr(registry, "_owner_designated_repo_target", lambda entry: "")

        async def _fetch(*a, **k):
            return None

        monkeypatch.setattr(registry, "_fetch_app_manifest", _fetch)
        dev_row = {"name": "demo", "gitUrl": "https://github.com/o/demo.git", "branch": "dev"}
        got = await registry._resolve_manifest(dict(dev_row))
        assert "description" not in got
        assert got.get("version") is None

    @pytest.mark.asyncio
    async def test_refresh_expiry_updates_available_version_for_not_installed_app(
        self, cache_dir, monkeypatch
    ):
        # After the refresh path expires the coordinates' cache, the next
        # listing resolve refetches and surfaces the NEW available version;
        # install-status enrichment keeps the row not-installed.
        row = {"name": "demo", "gitUrl": "https://github.com/o/demo.git", "branch": "main"}
        registry._write_manifest_cache(row, {"version": "1.0.0"})
        registry._expire_cache_file(registry._manifest_cache_path(row))
        monkeypatch.setattr(registry, "_owner_designated_repo_target", lambda entry: "")

        async def _fetch(*a, **k):
            return {"version": "2.0.0"}

        monkeypatch.setattr(registry, "_fetch_app_manifest", _fetch)
        got = await registry._resolve_manifest(dict(row))
        assert got["version"] == "2.0.0"
        enriched = registry._enrich_with_install_status([got], installed_map={})
        assert enriched[0]["installed"] is False
        assert "installedVersion" not in enriched[0]

    @pytest.mark.asyncio
    async def test_installed_and_available_versions_stay_distinct(self, cache_dir, monkeypatch):
        row = {"name": "demo", "gitUrl": "https://github.com/o/demo.git", "branch": "main"}
        registry._write_manifest_cache(row, {"version": "2.0.0"})
        got = await registry._resolve_manifest(dict(row))
        assert got["version"] == "2.0.0"
        enriched = registry._enrich_with_install_status(
            [got], installed_map={"demo": {"version": "1.0.0", "enabled": True}}
        )
        assert enriched[0]["installedVersion"] == "1.0.0"
        assert enriched[0]["version"] == "2.0.0"
        assert enriched[0]["updateAvailable"] is True


class TestManifestNegativeCache:
    """A failed listing-time app.json fetch is remembered for an hour, so
    repeated listings stop re-cloning the same failing source."""

    _ROW = {"name": "demo", "gitUrl": "https://github.com/o/demo.git", "branch": "main"}

    @pytest.mark.asyncio
    async def test_repeated_listings_fetch_once_for_a_failing_source(self, cache_dir, monkeypatch):
        # The repro: three listing passes over a source whose app.json cannot
        # be fetched must hit the network ONCE, not once per pass. The first
        # failure is negative-cached; passes 2 and 3 read the cache and skip.
        monkeypatch.setattr(registry, "_owner_designated_repo_target", lambda entry: "")
        calls = 0

        async def _fetch(*a, **k):
            nonlocal calls
            if k.get("allow_remote", True):
                calls += 1
            return None

        monkeypatch.setattr(registry, "_fetch_app_manifest", _fetch)
        for _ in range(3):
            got = await registry._resolve_manifest(dict(self._ROW))
            assert got == self._ROW
        assert calls == 1

    @pytest.mark.asyncio
    async def test_negative_cache_lapses_and_the_next_listing_retries(self, cache_dir, monkeypatch):
        # After the negative TTL lapses, the next listing fetches again so a
        # since-fixed source is picked up without explicit invalidation.
        monkeypatch.setattr(registry, "_owner_designated_repo_target", lambda entry: "")
        calls = 0

        async def _fetch(*a, **k):
            nonlocal calls
            if k.get("allow_remote", True):
                calls += 1
            return None

        monkeypatch.setattr(registry, "_fetch_app_manifest", _fetch)
        await registry._resolve_manifest(dict(self._ROW))
        assert calls == 1
        # Backdate the miss record past its TTL.
        miss = registry._manifest_negative_cache_path(self._ROW)
        past = time.time() - registry._MANIFEST_NEGATIVE_CACHE_TTL - 60
        os.utime(miss, (past, past))
        assert registry._read_manifest_negative_cache(self._ROW) is False
        await registry._resolve_manifest(dict(self._ROW))
        assert calls == 2

    @pytest.mark.asyncio
    async def test_one_sources_failure_does_not_suppress_another(self, cache_dir, monkeypatch):
        # The miss record is keyed on full source coordinates, so a failure for
        # branch `main` never suppresses the fetch for the same app on `dev`.
        monkeypatch.setattr(registry, "_owner_designated_repo_target", lambda entry: "")
        fetched: list[str] = []

        async def _fetch(repo, branch, *a, **k):
            if k.get("allow_remote", True):
                fetched.append(branch)
            return None

        monkeypatch.setattr(registry, "_fetch_app_manifest", _fetch)
        main_row = {"name": "demo", "gitUrl": "https://github.com/o/demo.git", "branch": "main"}
        dev_row = {"name": "demo", "gitUrl": "https://github.com/o/demo.git", "branch": "dev"}
        await registry._resolve_manifest(dict(main_row))
        await registry._resolve_manifest(dict(dev_row))
        assert fetched == ["main", "dev"]
        # main stays suppressed, dev gets its own record.
        assert registry._read_manifest_negative_cache(main_row) is True
        assert registry._read_manifest_negative_cache(dev_row) is True

    @pytest.mark.asyncio
    async def test_success_after_expiry_is_cached_as_success_not_a_miss(
        self, cache_dir, monkeypatch
    ):
        # A source that fails and then returns a manifest after the marker
        # lapses is cached as a SUCCESS, and later listings merge it.
        monkeypatch.setattr(registry, "_owner_designated_repo_target", lambda entry: "")
        result: dict | None = None

        async def _fetch(*a, **k):
            return result

        monkeypatch.setattr(registry, "_fetch_app_manifest", _fetch)
        await registry._resolve_manifest(dict(self._ROW))  # fails -> miss cached
        assert registry._read_manifest_negative_cache(self._ROW) is True
        # Lapse the miss, then let the fetch succeed.
        miss = registry._manifest_negative_cache_path(self._ROW)
        past = time.time() - registry._MANIFEST_NEGATIVE_CACHE_TTL - 60
        os.utime(miss, (past, past))
        result = {"description": "now here", "version": "1.2.3"}
        got = await registry._resolve_manifest(dict(self._ROW))
        assert got["description"] == "now here"
        assert registry._read_manifest_cache(self._ROW) == result

    @pytest.mark.asyncio
    async def test_installed_clone_is_read_while_a_miss_is_fresh(
        self, cache_dir, monkeypatch, tmp_path
    ):
        # A listing fetch fails, then the app is installed. While the miss is
        # still fresh, the next listing must read the installed clone's
        # app.json and must not clone the remote.
        real_fetch = registry._fetch_app_manifest
        monkeypatch.setattr(registry, "_owner_designated_repo_target", lambda entry: "")
        monkeypatch.setattr(registry, "_fetch_app_manifest", AsyncMock(return_value=None))
        await registry._resolve_manifest(dict(self._ROW))
        assert registry._read_manifest_negative_cache(self._ROW) is True
        monkeypatch.setattr(registry, "_fetch_app_manifest", real_fetch)

        src = tmp_path / "app-sources" / "demo"
        src.mkdir(parents=True)
        installed = {"description": "installed copy", "version": "2.0.0"}
        (src / "app.json").write_text(json.dumps(installed), encoding="utf-8")
        monkeypatch.setattr(registry, "app_source_dir", lambda n: src)

        async def _true(*a, **k):
            return True

        monkeypatch.setattr(registry, "_clone_origin_matches", _true)
        monkeypatch.setattr(registry, "_clone_branch_matches", _true)

        def _no_remote(url):
            raise AssertionError("remote clone attempted while the miss is fresh")

        monkeypatch.setattr(registry, "is_clone_host_trusted", _no_remote)
        got = await registry._resolve_manifest(dict(self._ROW))
        assert got["description"] == "installed copy"
        assert got["version"] == "2.0.0"

    @pytest.mark.asyncio
    async def test_fresh_miss_with_no_installed_clone_skips_the_remote(
        self, cache_dir, monkeypatch, tmp_path
    ):
        # With no installed clone, a fresh miss still keeps the remote off,
        # and the marker's age is not reset by the skipped listing.
        real_fetch = registry._fetch_app_manifest
        monkeypatch.setattr(registry, "_owner_designated_repo_target", lambda entry: "")
        monkeypatch.setattr(registry, "_fetch_app_manifest", AsyncMock(return_value=None))
        await registry._resolve_manifest(dict(self._ROW))
        monkeypatch.setattr(registry, "_fetch_app_manifest", real_fetch)

        miss = registry._manifest_negative_cache_path(self._ROW)
        aged = time.time() - 600
        os.utime(miss, (aged, aged))
        monkeypatch.setattr(registry, "app_source_dir", lambda n: tmp_path / "absent")

        def _no_remote(url):
            raise AssertionError("remote clone attempted while the miss is fresh")

        monkeypatch.setattr(registry, "is_clone_host_trusted", _no_remote)
        assert await registry._resolve_manifest(dict(self._ROW)) == self._ROW
        assert abs(miss.stat().st_mtime - aged) < 1

    @pytest.mark.asyncio
    async def test_install_path_is_not_short_circuited_by_a_listing_miss(
        self, cache_dir, monkeypatch
    ):
        # The install path calls _fetch_app_manifest directly. With a fresh
        # listing miss on disk, that real function must still start its fetch.
        real_fetch = registry._fetch_app_manifest
        monkeypatch.setattr(registry, "_owner_designated_repo_target", lambda entry: "")
        monkeypatch.setattr(registry, "_fetch_app_manifest", AsyncMock(return_value=None))
        await registry._resolve_manifest(dict(self._ROW))
        assert registry._read_manifest_negative_cache(self._ROW) is True

        started: list[str] = []

        def _target_check(target):
            started.append(target)
            return True  # refuse, so the test never touches the network

        monkeypatch.setattr(manifests_mod, "_git_target_is_unsupported", _target_check)
        assert await real_fetch("", "main", app_name="demo", git_url=self._ROW["gitUrl"]) is None
        assert started == [self._ROW["gitUrl"]]


class _RefusedClone(_FakeProc):
    """A clone that exits 128 with *stderr*."""

    def __init__(self, stderr: bytes) -> None:
        super().__init__(returncode=128)
        self._stderr = stderr

    async def communicate(self) -> tuple[bytes, bytes]:
        return b"", self._stderr


class TestSshSignInRefusal:
    """ssh refuses a sign-in before it names a repository, so a listing asks a
    refusing ssh destination once instead of cloning every app there."""

    @staticmethod
    def _rows(*urls: str) -> list[dict[str, str]]:
        return [{"name": f"app{i}", "gitUrl": url} for i, url in enumerate(urls)]

    async def _list(self, monkeypatch, tmp_path, stderr: bytes, rows) -> list[str]:
        """Resolve *rows* in turn over clones that fail with *stderr*; the cloned URLs."""
        monkeypatch.setattr(registry, "is_clone_host_trusted", lambda url: True)
        _tmp_clone_dir(monkeypatch, tmp_path)
        spawned = _fake_sandbox(monkeypatch, [_RefusedClone(stderr) for _ in rows])
        for row in rows:
            assert await registry._resolve_manifest(dict(row)) == row
        return [argv[-2] for argv in spawned]

    @pytest.mark.asyncio
    async def test_rows_at_a_destination_that_refused_the_sign_in_clone_once(
        self, cache_dir, monkeypatch, tmp_path
    ):
        refusal = (
            b"git@git.example.com: Permission denied (publickey).\r\n"
            b"fatal: Could not read from remote repository.\n"
        )
        rows = self._rows(
            *(f"git@git.example.com:acme/app{i}.git" for i in range(4)),
            "other@git.example.com:acme/app4.git",
        )
        cloned = await self._list(monkeypatch, tmp_path, refusal, rows)
        # The other user at the same host signs in on its own.
        assert cloned == [rows[0]["gitUrl"], rows[4]["gitUrl"]]
        assert all(registry._read_manifest_negative_cache(row) for row in rows)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("branch", "echo"),
        [
            pytest.param(
                "main",
                b"fatal: 'acme/git@git.example.com: Permission denied (publickey).' "
                b"does not appear to be a git repository\n",
                id="path",
            ),
            pytest.param(
                "missing\u2028Permission denied (publickey).\u2028missing",
                "fatal: Remote branch missing\u2028Permission denied (publickey).\u2028"
                "missing not found in upstream origin\n".encode(),
                id="branch-with-line-separators",
            ),
            pytest.param(
                "missing\nPermission denied (publickey).\nmissing",
                b"fatal: Remote branch missing\nPermission denied (publickey).\n"
                b"missing not found in upstream origin\n",
                id="branch-spanning-lines",
            ),
        ],
    )
    async def test_index_text_git_echoes_that_spells_the_refusal_is_not_one(
        self, cache_dir, monkeypatch, tmp_path, branch, echo
    ):
        # git echoes the index-chosen path and branch in its own errors; only ssh's
        # whole line counts.
        rows = self._rows(*(f"git@git.example.com:acme/app{i}.git" for i in range(2)))
        rows[0]["branch"] = branch
        assert await self._list(monkeypatch, tmp_path, echo, rows) == [r["gitUrl"] for r in rows]

    @pytest.mark.asyncio
    async def test_refresh_asks_a_refusing_destination_again(self, monkeypatch):
        monkeypatch.setitem(registry._SSH_SIGN_IN_REFUSED, "git@git.example.com", time.monotonic())
        monkeypatch.setattr(registry, "_effective_registries", lambda: [])
        monkeypatch.setattr(registry, "list_registry", AsyncMock(return_value=[]))
        await registry.refresh_registries()
        assert registry._SSH_SIGN_IN_REFUSED == {}


class TestMergeManifest:
    def test_display_fields_come_from_the_manifest(self):
        merged = registry._merge_manifest(
            {"name": "demo", "repo": "o/demo", "branch": "main"},
            {
                "displayName": "Demo",
                "description": "d",
                "version": "1.2.3",
                "author": "someone",
                "tags": ["a"],
                "highlights": ["h"],
                "useCases": ["u"],
                "configuration": ["c"],
                "license": "MIT",
                "minKiroCrewVersion": "0.1.0",
            },
        )
        assert merged["displayName"] == "Demo"
        assert merged["tags"] == ["a"]
        assert merged["useCases"] == ["u"]
        assert merged["configuration"] == ["c"]
        assert merged["minKiroCrewVersion"] == "0.1.0"
        # Registry-only fields survive.
        assert merged["name"] == "demo" and merged["branch"] == "main"

    def test_runtime_fields_are_nested_under_manifest(self):
        merged = registry._merge_manifest(
            {"name": "demo", "repo": "o/demo"},
            {
                "agents": ["a"],
                "skills": ["s"],
                "crons": [],
                "mcpServers": {},
                "permissions": {"x": 1},
                "setup": {"onInstall": "echo hi"},
                "ui": {"panel": True},
                "openCommand": "open",
            },
        )
        assert merged["manifest"]["setup"] == {"onInstall": "echo hi"}
        assert merged["manifest"]["openCommand"] == "open"

    def test_the_desktop_declaration_reaches_the_trust_prompt(self):
        desktop = {"windows": [{"id": "pet", "entry": "pet.mjs", "kind": "background"}]}
        merged = registry._merge_manifest({"name": "demo", "repo": "o/demo"}, {"desktop": desktop})
        assert merged["manifest"]["desktop"] == desktop

    def test_no_manifest_key_means_no_manifest_block(self):
        merged = registry._merge_manifest({"name": "demo", "repo": "o/demo"}, {})
        assert "manifest" not in merged

    def test_platform_config_is_carried_over(self):
        merged = registry._merge_manifest(
            {"name": "demo", "repo": "o/demo"}, {"platform": {"os": ["macos"]}}
        )
        assert merged["platform"] == {"os": ["macos"]}

    def test_image_paths_become_blob_proxy_urls(self):
        merged = registry._merge_manifest(
            {"name": "demo", "repo": "o/demo"},
            {
                "iconPath": "assets/icon.png",
                "icon": "sparkles",
                "screenshots": ["a.png", "b.png"],
                "screenshotsDark": ["a-dark.png"],
                "heroImage": "hero.png",
                "heroImageDark": "hero-dark.png",
                "heroImageDetail": "detail.png",
                "heroImageDetailDark": "detail-dark.png",
            },
        )
        assert merged["iconUrl"] == "/api/apps/blob?repo=o/demo&path=assets/icon.png"
        assert merged["icon"] == "sparkles"
        assert merged["screenshots"] == [
            "/api/apps/blob?repo=o/demo&path=a.png",
            "/api/apps/blob?repo=o/demo&path=b.png",
        ]
        assert merged["screenshotsDark"] == ["/api/apps/blob?repo=o/demo&path=a-dark.png"]
        assert merged["heroImage"] == "/api/apps/blob?repo=o/demo&path=hero.png"
        assert merged["heroImageDark"] == "/api/apps/blob?repo=o/demo&path=hero-dark.png"
        assert merged["heroImageDetail"] == "/api/apps/blob?repo=o/demo&path=detail.png"
        assert merged["heroImageDetailDark"] == "/api/apps/blob?repo=o/demo&path=detail-dark.png"

    def test_blob_urls_never_embed_registry_clone_credentials(self):
        secret = "BlobProxySecret"
        merged = registry._merge_manifest(
            {"name": "demo", "repo": f"https://user:{secret}@example.com/o/demo.git"},
            {"iconPath": "assets/icon.png", "screenshots": ["shot.png"]},
        )

        wire = json.dumps(merged)
        assert secret not in wire
        assert "user:" not in wire
        assert "repo=https://example.com/o/demo.git" in wire

    def test_without_a_repo_no_blob_urls_are_minted(self):
        merged = registry._merge_manifest(
            {"name": "demo"},
            {"iconPath": "icon.png", "screenshots": ["a.png"], "heroImage": "h.png"},
        )
        assert "iconUrl" not in merged
        assert "screenshots" not in merged
        assert "heroImage" not in merged

    def test_the_entry_is_not_mutated(self):
        entry = {"name": "demo", "repo": "o/demo"}
        registry._merge_manifest(entry, {"description": "d"})
        assert entry == {"name": "demo", "repo": "o/demo"}


class TestEnrichWithInstallStatus:
    def test_installed_app_carries_manager_state(self):
        rows = registry._enrich_with_install_status(
            [{"name": "demo", "version": "2.0.0"}],
            {
                "demo": {
                    "version": "1.0.0",
                    "enabled": True,
                    "origin": "registry",
                    "resources": "app",
                    "lifecycle": "app",
                }
            },
        )
        row = rows[0]
        assert row["installed"] is True
        assert row["installedVersion"] == "1.0.0"
        assert row["enabled"] is True
        assert row["resources"] == "app"
        assert row["updateAvailable"] is True

    def test_externally_detected_app_is_marked_external(self):
        rows = registry._enrich_with_install_status(
            [{"name": "demo", "version": "2.0.0"}], {}, detected={"demo"}
        )
        row = rows[0]
        assert row["installed"] is True
        assert row["installedVersion"] == "unknown"
        assert row["origin"] == "external"
        assert row["updateAvailable"] is False

    def test_not_installed_app_reports_no_update(self):
        rows = registry._enrich_with_install_status([{"name": "demo"}], {})
        assert rows[0]["installed"] is False
        assert rows[0]["updateAvailable"] is False

    def test_external_row_never_inherits_origin_from_a_same_named_install(self):
        """An external registry row named after an installed
        built-in must not get that app's ``origin`` cross-stamped by name —
        the wire value would contradict the ``provenance: "external"`` stamped
        beside it."""
        rows = registry._enrich_with_install_status(
            [{"name": "meetings", "_registry": "third-party", "version": "9.0.0"}],
            {"meetings": {"version": "1.0.0", "enabled": True, "origin": "builtin"}},
        )
        row = rows[0]
        assert "origin" not in row
        # Install-state facts about the machine still flow: only the
        # trust-adjacent field is withheld.
        assert row["installed"] is True
        assert row["installedVersion"] == "1.0.0"

    def test_provenance_external_row_is_also_refused_the_origin_copy(self):
        rows = registry._enrich_with_install_status(
            [{"name": "demo", "provenance": "external"}],
            {"demo": {"version": "1.0.0", "origin": "builtin"}},
        )
        assert "origin" not in rows[0]

    def test_non_external_row_still_receives_origin(self):
        rows = registry._enrich_with_install_status(
            [{"name": "demo"}],
            {"demo": {"version": "1.0.0", "origin": "builtin"}},
        )
        assert rows[0]["origin"] == "builtin"


class TestApplyTrustFields:
    def test_external_row_can_never_self_verify_or_self_feature(self):
        rows = registry._apply_trust_fields(
            [
                {
                    "name": "demo",
                    "_registry": "third-party",
                    "_index_author": "kirocrew",
                    "verified": True,
                    "provenance": "official",
                    "featured": True,
                }
            ]
        )
        assert rows[0]["provenance"] == "external"
        assert rows[0]["verified"] is False
        assert "featured" not in rows[0]
        assert "_index_author" not in rows[0]

    def test_builtin_row_is_verified(self):
        rows = registry._apply_trust_fields([{"name": "demo", "origin": "builtin"}])
        assert rows[0]["provenance"] == "builtin"
        assert rows[0]["verified"] is True

    def test_core_row_is_verified_only_from_the_index_author(self):
        rows = registry._apply_trust_fields(
            [
                {"name": "a", "_index_author": "KiroCrew"},  # brand-ok: see catalog._fold_author
                {"name": "b", "_index_author": "someone-else"},
                {"name": "c", "_index_author": {"name": "kirocrew"}},
            ]
        )
        assert [r["verified"] for r in rows] == [True, False, False]
        assert all(r["provenance"] == "official" for r in rows)

    def test_external_row_origin_is_scrubbed_at_the_trust_boundary(self):
        """An index-published (or name-collision-inherited)
        ``origin`` on an external row is dropped, so the wire never carries
        ``origin: "builtin"`` beside ``provenance: "external"``."""
        rows = registry._apply_trust_fields(
            [{"name": "demo", "_registry": "third-party", "origin": "builtin"}]
        )
        assert rows[0]["provenance"] == "external"
        assert "origin" not in rows[0]

    def test_external_row_keeps_the_server_stamped_external_origin(self):
        rows = registry._apply_trust_fields(
            [{"name": "demo", "_registry": "third-party", "origin": "external"}]
        )
        assert rows[0]["origin"] == "external"
        assert rows[0]["provenance"] == "external"


class TestVersionNewer:
    @pytest.mark.parametrize(
        "registry_ver,installed_ver,expected",
        [
            ("2.0.0", "1.0.0", True),
            ("1.0.1", "1.0.0", True),
            ("1.0.0", "1.0.0", False),
            ("1.0.0", "2.0.0", False),
            ("1.1", "1.0.9", True),
            ("2", "1.9.9", True),
            ("2.0.0-beta.1", "1.9.9", True),
            ("1.0.0+build.9", "1.0.0", False),
            ("not-a-version", "1.0.0", False),
            ("1.0.0", "", False),
            ("", "", False),
            # A PEP 440 suffix with no separator, as every insider build stamps.
            ("0.5.0", "0.4.0rc3", True),
            # The final release is newer than its own release candidate.
            ("0.4.0", "0.4.0rc3", True),
            ("v0.4.0", "0.4.0rc3", True),
            ("1.0.0", "1.0.0-beta.1", True),
            ("1.0.0+build.9", "1.0.0-rc.1", True),
            # ...but not the other way round, and two pre-releases stay unordered.
            ("0.4.0rc3", "0.4.0", False),
            ("0.4.0rc4", "0.4.0rc3", False),
            ("1.0.0-rc.1", "1.0.0+build.9", False),
            # A leading "v" on either side.
            ("v1.1.0", "1.0.0", True),
            ("1.1.0", "v1.0.0", True),
            # A numeric semver pre-release, and whitespace padding int() accepts.
            ("2.0.0-1", "1.0.0", True),
            ("1.0.0-0.3.7", "0.9.0", True),
            (" 1.1.0", "1.0.0\n", True),
        ],
    )
    def test_version_newer(self, registry_ver, installed_ver, expected):
        assert registry._version_newer(registry_ver, installed_ver) is expected

    def test_non_string_input_is_conservative(self):
        assert registry._version_newer(None, "1.0.0") is False


class TestExternalRegistryAvailableVersion:
    """An installed external-registry app's available version comes from the index.

    The listing reads an installed app's ``app.json`` from its persistent checkout,
    which is the tree that was INSTALLED, so the manifest's ``version`` there always
    equals the installed one. The index row is the only listing input that has seen
    the registry's newer release.
    """

    _ROW = {
        "name": "demo",
        "gitUrl": "https://git.example.com/team/demo.git",
        "branch": "main",
        "_registry": "team-registry",
    }

    @pytest.fixture()
    def installed_checkout(self, cache_dir, monkeypatch, tmp_path):
        src = tmp_path / "app-sources" / "demo"
        src.mkdir(parents=True)
        monkeypatch.setattr(registry, "app_source_dir", lambda n: src)

        async def _true(*a, **k):
            return True

        monkeypatch.setattr(registry, "_clone_origin_matches", _true)
        monkeypatch.setattr(registry, "_clone_branch_matches", _true)
        monkeypatch.setattr(registry, "_owner_designated_repo_target", lambda entry: "")

        def _write(version: str) -> None:
            (src / "app.json").write_text(
                json.dumps({"name": "demo", "version": version}), encoding="utf-8"
            )

        return _write

    async def _list(self, monkeypatch, index_row, installed_version="0.3.0"):
        async def _external():
            return [dict(index_row)]

        monkeypatch.setattr(registry, "_load_external_registries", _external)
        installed_map = {"demo": {"version": installed_version, "enabled": True}}
        rows, detected = await registry._append_external_registry_apps([], set(), installed_map)
        return registry._apply_trust_fields(
            registry._enrich_with_install_status(rows, installed_map, detected)
        )

    @pytest.mark.asyncio
    async def test_index_bump_shows_an_update_for_the_installed_checkout(
        self, installed_checkout, monkeypatch
    ):
        installed_checkout("0.3.0")
        rows = await self._list(monkeypatch, {**self._ROW, "version": "0.3.1"})
        row = rows[0]
        assert row["installedVersion"] == "0.3.0"
        assert row["updateAvailable"] is True
        assert row["version"] == "0.3.1"

    @pytest.mark.asyncio
    async def test_unchanged_index_reports_no_update(self, installed_checkout, monkeypatch):
        installed_checkout("0.3.0")
        rows = await self._list(monkeypatch, {**self._ROW, "version": "0.3.0"})
        assert rows[0]["updateAvailable"] is False
        assert rows[0]["version"] == "0.3.0"

    @pytest.mark.asyncio
    async def test_index_without_a_version_keeps_the_manifest_answer(
        self, installed_checkout, monkeypatch
    ):
        installed_checkout("0.3.0")
        rows = await self._list(monkeypatch, dict(self._ROW))
        assert rows[0]["updateAvailable"] is False
        assert rows[0]["version"] == "0.3.0"

    @pytest.mark.asyncio
    async def test_an_older_index_version_never_lowers_a_newer_manifest(
        self, cache_dir, monkeypatch
    ):
        # A manifest fetched from the remote tip (cached) can be ahead of a lagging index.
        registry._write_manifest_cache(self._ROW, {"name": "demo", "version": "0.4.0"})
        rows = await self._list(monkeypatch, {**self._ROW, "version": "0.3.1"})
        assert rows[0]["updateAvailable"] is True
        assert rows[0]["version"] == "0.4.0"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["not-a-version", "1.0.0 <b>", "", 7, None, ["1.0.0"]])
    async def test_a_malformed_index_version_is_ignored(self, installed_checkout, monkeypatch, bad):
        installed_checkout("0.3.0")
        rows = await self._list(monkeypatch, {**self._ROW, "version": bad})
        assert rows[0]["updateAvailable"] is False
        assert rows[0]["version"] == "0.3.0"
