"""A tree git produced is removed with ``rmtree_force``, never ``ignore_errors``.

git writes every object, pack and index under ``.git`` read-only. Windows refuses to
unlink such a file whatever its directory allows, ``shutil.rmtree(..., ignore_errors=True)``
swallows each refusal, and the caller carries on as if the tree were gone. POSIX asks the
directory's write bit instead, so the same call succeeds there and the residue never shows
locally.

Rule 1: removing a tree git produced clears the read-only bit and retries.
Rule 2: a restore into a path whose replacement could not be removed still lands.
Rule 3: every site that removes a git-produced tree routes through the one helper.
Rule 4: the settled removal waits out a file another process still holds open.
Rule 5: an entry past 260 characters, which git writes under ``core.longpaths``, goes too.

Rule 1 runs against ``windows_sim.readonly_unlink_refused`` on every OS and, for the
``real`` parameter, against the real file attribute on a Windows runner. Rules 2 and 4
hold a file back with ``windows_sim.unlink_sharing_violation``. Rule 3 reads the source.
Rule 5 runs on a Windows runner only: the 260-character limit is Win32's.
"""

from __future__ import annotations

import ast
import errno
import logging
import os
from pathlib import Path
from typing import Any, Iterator

import pytest
from snapshot_helpers import unpinnable_argv
from windows_sim import readonly_unlink_refused, unlink_sharing_violation

import kiro_crew
from kiro_crew import platform_compat
from kiro_crew import platform_compat_files as pcf
from kiro_crew import snapshot as snap
from kiro_crew.apps import registry
from kiro_crew.pod import runtime as pod_runtime
from kiro_crew.pod.config import PodConfig

#: The real read-only attribute exists only on Windows, so that parameter is collected
#: only there. The simulated one runs everywhere.
_READ_ONLY_PARAMS = ["simulated"] if platform_compat.IS_POSIX else ["simulated", "real"]

_PACK = "pack-0123456789abcdef0123456789abcdef01234567.pack"


@pytest.fixture(params=_READ_ONLY_PARAMS)
def read_only_objects(request: pytest.FixtureRequest) -> Iterator[None]:
    """Run where a read-only file cannot be unlinked: simulated anywhere, for real on Windows."""
    if request.param == "real":
        yield
        return
    with readonly_unlink_refused():
        yield


def _plant_checkout(root: Path) -> Path:
    """What ``git clone`` leaves at *root*: a pack and a loose object, both read-only."""
    pack = root / ".git" / "objects" / "pack" / _PACK
    loose = root / ".git" / "objects" / "ab" / ("c" * 38)
    for blob in (pack, loose):
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(b"PACK")
        os.chmod(blob, 0o444)
    (root / "app.json").write_text("{}", encoding="utf-8")
    return pack


class TestRule1RemovingAGitTreeClearsTheReadOnlyBit:
    def test_the_retention_sweep_retires_an_aged_checkout(
        self, tmp_path: Path, read_only_objects: None
    ) -> None:
        sources = tmp_path / "app-sources"
        aside = sources / "demoapp.stale-0123abcd"
        _plant_checkout(aside)
        aged = aside.stat().st_mtime + registry._STALE_CHECKOUT_RETENTION_DAYS * 86400 + 3600

        assert registry._sweep_stale_checkouts_sync(sources, aged) == [aside.name]
        assert not aside.exists()

    @pytest.mark.asyncio
    async def test_a_rejected_fresh_clone_is_removed_and_the_previous_checkout_restored(
        self, tmp_path: Path, read_only_objects: None
    ) -> None:
        pkg = tmp_path / "demo"
        _plant_checkout(pkg)
        stale = tmp_path / "demo.stale-0123abcd"
        stale.mkdir()
        (stale / "mine.txt").write_text("local edit", encoding="utf-8")
        log: list[str] = []

        await registry._unpoison_rejected_checkout(
            "demo",
            pkg,
            log,
            git_url="https://github.com/acme/demo.git",
            checkout_preexisted=False,
            pre_pull_commit="",
            restore_from=stale,
        )

        assert (pkg / "mine.txt").read_text(encoding="utf-8") == "local edit"
        assert not (pkg / ".git").exists()
        assert not stale.exists()
        # Removed, not merely set aside: a `.partial-*` sibling is what a survivor becomes.
        assert [p.name for p in tmp_path.iterdir() if ".partial-" in p.name] == []
        assert any("Restored the previous checkout" in line for line in log)

    def test_a_replace_restore_replaces_a_live_checkout(
        self, tmp_path: Path, read_only_objects: None
    ) -> None:
        # The mutation phase alone: the simulator reads every platform branch as Windows.
        bundle = tmp_path / "bundle"
        (bundle / "workspace" / "proj").mkdir(parents=True)
        (bundle / "workspace" / "proj" / "notes.md").write_text("bundled", encoding="utf-8")
        home = tmp_path / "home"
        _plant_checkout(home / "workspace" / "proj")

        snap._do_replace_mutations(
            bundle,
            home,
            tmp_path / "rollback",
            ["workspace"],
            [],
            set(),
            allow_unpinned=bool(unpinnable_argv()),
        )

        assert sorted(p.name for p in (home / "workspace" / "proj").iterdir()) == ["notes.md"]

    def test_a_rollback_removes_the_checkout_a_failed_restore_installed(
        self, tmp_path: Path, read_only_objects: None
    ) -> None:
        backup = tmp_path / "rollback"
        (backup / "workspace").mkdir(parents=True)
        (backup / "workspace" / "note.md").write_text("saved", encoding="utf-8")
        home = tmp_path / "home"
        _plant_checkout(home / "workspace" / "proj")

        failed = snap._restore_everything_from_rollback(
            backup, home, ["workspace"], {"workspace"}, allow_unpinned=bool(unpinnable_argv())
        )

        assert failed == []
        assert sorted(p.name for p in (home / "workspace").iterdir()) == ["note.md"]

    def test_a_refused_restore_removes_its_partial_rollback_copy(
        self, tmp_path: Path, read_only_objects: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        backup = tmp_path / "rollback"
        _plant_checkout(backup / "workspace" / "proj")

        snap._discard_partial_rollback(backup, None, tmp_path / "never-made")

        out = capsys.readouterr().out
        assert not backup.exists()
        assert out.count("Removed partial rollback copy") == 1
        assert "Partial rollback copy left" not in out

    def test_a_rollback_copy_that_cannot_be_looked_up_is_named(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        backup = tmp_path / "rollback"
        backup.mkdir()
        real_lstat, real_stat = os.lstat, os.stat

        def lookup(real: Any) -> Any:
            def failing(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
                if os.fspath(path) == str(backup):
                    raise OSError(errno.EIO, "simulated I/O error", str(path))
                return real(path, *args, **kwargs)

            return failing

        with monkeypatch.context() as patched:
            patched.setattr(os, "lstat", lookup(real_lstat))
            patched.setattr(os, "stat", lookup(real_stat))
            snap._discard_partial_rollback(backup)

        out = capsys.readouterr().out
        assert f"Partial rollback copy left at: {backup}/" in out
        assert "Removed partial rollback copy" not in out
        assert backup.is_dir()

    def test_a_pod_home_goes_with_the_clones_its_gateway_adopted_apps_from(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_only_objects: None
    ) -> None:
        # A Windows host is never also macOS, whose reclaim takes a POSIX directory lock.
        monkeypatch.setattr(pod_runtime, "IS_MACOS", False)
        monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
        cfg = PodConfig.load()
        home = cfg.home_dir("served")
        _plant_checkout(home / "app-sources" / "demoapp")

        assert pod_runtime.cleanup_home(cfg, "served") == 0
        assert not home.exists()

    @pytest.mark.skipif(not platform_compat.IS_POSIX, reason="POSIX walks the tree by descriptor")
    def test_a_posix_restore_removal_never_retries_a_refused_unlink_by_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A retry by full path resolves every component again, so a directory swapped for
        # a symlink after the refusal would aim the unlink outside the tree.
        root = tmp_path / "workspace"
        (root / "proj").mkdir(parents=True)
        (root / "proj" / "security_policy.json").write_text("{}", encoding="utf-8")
        by_path: list[str] = []

        def _refusing(path: str, *args: object, dir_fd: int | None = None, **kw: object) -> None:
            if dir_fd is None:
                by_path.append(os.fspath(path))
            raise PermissionError(errno.EACCES, "refused", os.fspath(path))

        monkeypatch.setattr(os, "unlink", _refusing)
        with pytest.raises(PermissionError):
            snap._rmtree_or_raise(root)

        assert by_path == []


class TestRule2TheRestoreLandsWhenTheReplacementSurvives:
    """A file another process holds open still refuses to unlink after the read-only bit
    is cleared, so the rejected checkout can outlive the removal. The previous checkout
    is restored regardless: the survivor is renamed aside, not collided with."""

    @pytest.mark.asyncio
    async def test_the_previous_checkout_is_restored_beside_the_survivor(
        self, tmp_path: Path
    ) -> None:
        pkg = tmp_path / "demo"
        pkg.mkdir()
        (pkg / "held.bin").write_bytes(b"open elsewhere")
        stale = tmp_path / "demo.stale-0123abcd"
        stale.mkdir()
        (stale / "mine.txt").write_text("local edit", encoding="utf-8")
        log: list[str] = []

        with unlink_sharing_violation(match="held.bin", times=10**6):
            await registry._unpoison_rejected_checkout(
                "demo",
                pkg,
                log,
                git_url="https://github.com/acme/demo.git",
                checkout_preexisted=False,
                pre_pull_commit="",
                restore_from=stale,
            )

        assert (pkg / "mine.txt").read_text(encoding="utf-8") == "local edit"
        survivors = [p for p in tmp_path.iterdir() if p.name.startswith("demo.partial-")]
        assert len(survivors) == 1
        assert (survivors[0] / "held.bin").exists()
        assert any("Restored the previous checkout" in line for line in log)


class TestRule4TheSettledRemovalWaitsOutAHeldFile:
    """Windows refuses to delete a file another process holds open until it lets go, so a
    clone removed right after its git was killed can stay. While an entry that
    stayed is held open, ``_rmtree_force_settled`` tries again, ``_RMTREE_MAX_ATTEMPTS``
    times; any other refusal gets one more try. The last try logs what stays and why."""

    @staticmethod
    def _scratch(tmp_path: Path) -> Path:
        tree = tmp_path / "kirocrew-store-art-x"
        _plant_checkout(tree / "branch")
        (tree / "branch" / ".git" / "objects" / "pack" / "tmp_pack_x").write_bytes(b"")
        return tree

    @pytest.mark.asyncio
    async def test_the_tree_goes_once_the_holder_lets_go(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        tree = self._scratch(tmp_path)
        monkeypatch.setattr(pcf, "_RMTREE_BACKOFF_SECONDS", 0)
        monkeypatch.setattr(
            platform_compat, "file_held_open_elsewhere", lambda p: Path(p).name == "tmp_pack_x"
        )

        # The first removal is refused twice (rmtree, then the hook's own retry).
        with (
            caplog.at_level(logging.WARNING, logger=pcf.logger.name),
            unlink_sharing_violation(match="tmp_pack_x", times=2),
        ):
            await registry._rmtree_force_settled(tree)

        assert not tree.exists()
        assert not [r for r in caplog.records if "Cannot remove" in r.getMessage()]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("held", "tries"),
        [
            pytest.param(True, pcf._RMTREE_MAX_ATTEMPTS, id="held-open"),
            pytest.param(False, 2, id="other-refusal"),
        ],
    )
    async def test_a_refusal_that_stays_stops_at_its_budget_and_says_why(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        held: bool,
        tries: int,
    ) -> None:
        tree = self._scratch(tmp_path)
        monkeypatch.setattr(pcf, "_RMTREE_BACKOFF_SECONDS", 0)
        monkeypatch.setattr(platform_compat, "file_held_open_elsewhere", lambda _p: held)
        real = pcf.rmtree_force
        calls: list[object] = []

        def _counted(path: str | os.PathLike[str], **kwargs: Any) -> bool:
            calls.append(path)
            return real(path, **kwargs)

        monkeypatch.setattr(platform_compat, "rmtree_force", _counted)

        with (
            caplog.at_level(logging.WARNING, logger=pcf.logger.name),
            unlink_sharing_violation(match="tmp_pack_x", times=10**6),
        ):
            await registry._rmtree_force_settled(tree)

        assert len(calls) == tries
        assert (tree / "branch" / ".git" / "objects" / "pack" / "tmp_pack_x").exists()
        warnings = [r.getMessage() for r in caplog.records if "Cannot remove" in r.getMessage()]
        assert len(warnings) == 1, warnings
        assert "(PermissionError: [WinError 32] simulated sharing violation" in warnings[0]


#: (file under src/kiro_crew, function, the tree it removes as written at the call, where
#: ``str(x)`` is written ``x``).
#: Each tree is one git produced: a clone, a ``--local`` clone, or a ``.git`` directory.
_GIT_TREE_SITES = [
    ("apps/registry_pipeline/recovery.py", "_sweep_stale_checkouts_sync", "child"),
    ("apps/registry_pipeline/install_rollback.py", "_unpoison_rejected_checkout", "pkg_dir"),
    ("apps/registry_pipeline/install_clone.py", "_clone_build_app_locked", "pkg_dir"),
    ("apps/routes_uninstall.py", "_run_uninstall", "ws_dir"),
    ("dashboard/handlers/themes_install.py", "_do_install", "tmp_root"),
    # A restored component tree can hold a git checkout (`workspace/` usually does).
    ("snapshot_restore.py", "_clear_store_directories", "entry"),
    ("snapshot_restore.py", "_do_replace_mutations", "d"),
    ("snapshot_restore.py", "_restore_everything_from_rollback", "target"),
    ("snapshot_restore.py", "_discard_partial_rollback", "d"),
    # `workspace create --copy-from` stages a copy that keeps the source's `.git`.
    ("cli_commands_workspace.py", "_handle_workspace", "staging"),
    ("cli_commands_workspace.py", "_handle_workspace._drop_staging", "staged_path"),
    ("cli_commands_workspace.py", "_handle_workspace._rollback_install", "staged_path"),
    ("dashboard/file_api/workspaces.py", "api_workspaces_create._drop_staging", "staging"),
    ("dashboard/file_api/workspaces.py", "api_workspaces_create", "staged_path"),
    # A pod HOME holds the clones its gateway adopts apps from (`app-sources/`).
    ("pod/runtime_home.py", "_rmtree_bounded", "unresolved"),
]

_HELPERS = frozenset({"rmtree_force", "_rmtree_force_settled", "_rmtree_or_raise"})


def _names(node: ast.AST, wanted: frozenset[str] | set[str]) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in wanted
    return isinstance(node, ast.Name) and node.id in wanted


def _find_function(tree: ast.AST, qualname: str) -> ast.AST | None:
    def walk(node: ast.AST, prefix: str) -> ast.AST | None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                if name == qualname:
                    return child
                found = walk(child, f"{name}.")
            else:
                found = walk(child, prefix)
            if found is not None:
                return found
        return None

    return walk(tree, "")


def _tree(node: ast.expr) -> str:
    """The tree a removal names: ``str(x)`` names the same one as ``x``."""
    if isinstance(node, ast.Call) and _names(node.func, {"str"}) and len(node.args) == 1:
        node = node.args[0]
    return ast.unparse(node)


def _removed_trees(scope: ast.AST) -> tuple[list[str], list[str]]:
    """(trees ``shutil.rmtree`` removes, trees the helper removes) written inside *scope*.

    A reference counts whether it is called (``rmtree(x)``) or handed to a thread
    (``to_thread(rmtree, x)``, ``run_in_executor(None, rmtree, x)``).
    """
    bare: list[str] = []
    routed: list[str] = []
    for call in (n for n in ast.walk(scope) if isinstance(n, ast.Call)):
        references = [(call.func, call.args)]
        references += [(arg, call.args[i + 1 :]) for i, arg in enumerate(call.args)]
        for reference, rest in references:
            if not rest:
                continue
            if _names(reference, {"rmtree"}):
                bare.append(_tree(rest[0]))
            elif _names(reference, _HELPERS):
                routed.append(_tree(rest[0]))
    return bare, routed


class TestRule3EverySiteUsesTheOneHelper:
    @pytest.mark.parametrize(
        ("rel", "qualname", "tree"),
        _GIT_TREE_SITES,
        ids=[f"{rel.rsplit('/', 1)[-1]}::{qualname}" for rel, qualname, _ in _GIT_TREE_SITES],
    )
    def test_a_git_tree_is_never_removed_by_shutil_rmtree(
        self, rel: str, qualname: str, tree: str
    ) -> None:
        source = (Path(kiro_crew.__file__).parent / rel).read_text(encoding="utf-8")
        scope = _find_function(ast.parse(source), qualname)
        assert scope is not None, f"{rel} no longer defines {qualname}; update _GIT_TREE_SITES"

        bare, routed = _removed_trees(scope)

        assert tree not in bare, f"{qualname} removes {tree} with shutil.rmtree"
        assert tree in routed, f"{qualname} does not remove {tree} through rmtree_force"

    def test_the_scan_sees_each_spelling(self) -> None:
        scope = ast.parse(
            "async def f(a, b, c, d, e):\n"
            "    shutil.rmtree(a, ignore_errors=True)\n"
            "    await asyncio.to_thread(shutil.rmtree, b, True)\n"
            "    await asyncio.to_thread(shutil.rmtree, str(e))\n"
            "    platform_compat.rmtree_force(c)\n"
            "    await loop.run_in_executor(None, _rmtree_force_settled, d)\n"
        )

        assert _removed_trees(scope) == (["a", "b", "e"], ["c", "d"])


class TestRule5AnEntryPastTheWindowsPathLimitIsRemoved:
    @pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="the 260-character limit is Win32's")
    def test_a_checkout_with_a_deep_path_is_removed(self, tmp_path: Path) -> None:
        clone = tmp_path / "clone"
        deep = os.path.join(os.path.abspath(clone), *["level-of-a-deeply-nested-tree"] * 10)
        os.makedirs("\\\\?\\" + deep)
        with open("\\\\?\\" + os.path.join(deep, "f.txt"), "w", encoding="utf-8") as fh:
            fh.write("deep")

        assert platform_compat.rmtree_force(clone) is True
        assert not clone.exists()
