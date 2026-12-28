"""Where ``kirocrew snapshot`` and ``kirocrew restore`` hold the data home in the clear.

Both make an unredacted copy while they run: the build stages every selected component,
the restore extracts the bundle. ``snapshot_scratch`` makes it under the masked
``transfer-staging`` root, in a directory of its own, never in the visible ``staging``
leaf, and removes it when the command returns, whether it succeeded, refused or raised.
A run the sandbox launched cannot write the masked root, so it stages in ``staging`` as
before.

Every copy is found by content: the cron store carries a planted session key, and a
probe at the point where the tree is complete lists every file holding it.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest
import snapshot_helpers
from test_snapshot import _make_snapshot, _setup_fake_kirocrew, unpinnable_argv

from kiro_crew import pinned_fs, sandbox_launch_mark
from kiro_crew import snapshot as snap
from kiro_crew import snapshot_build
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.deploy.transfer_staging import STAGING_DIR_LEAF, pinned_staging
from kiro_crew.snapshot_components import UnsafeComponentRoot
from kiro_crew.staging import STAGING_DIRNAME

# The shared autouse fixture, bound here by name so pytest registers it for this module.
_no_gateway = snapshot_helpers._no_gateway

#: The session key a cron job runs under, planted so every copy of the store is findable.
MARKER = "scratch-probe-session-key-5f0c1e"


def _copies(root: Path, *, live: Path | None = None) -> list[Path]:
    """Every file under *root* whose bytes hold :data:`MARKER`, except *live*."""
    found: list[Path] = []
    for current, _dirs, files in os.walk(root):
        for name in files:
            path = Path(current) / name
            if path == live:
                continue
            try:
                if MARKER.encode() in path.read_bytes():
                    found.append(path)
            except OSError:
                continue
    return found


def _entries(home: Path, leaf: str) -> list[str]:
    root = home / leaf
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "home"
    d.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(d))
    monkeypatch.delenv(sandbox_launch_mark.SANDBOX_MARKER, raising=False)
    _setup_fake_kirocrew(d)
    store = json.loads((d / _CRONS_FILE).read_text(encoding="utf-8"))
    store["jobs"][0]["session_key"] = MARKER
    (d / _CRONS_FILE).write_text(json.dumps(store), encoding="utf-8")
    return d


def _probe_the_build(
    monkeypatch: pytest.MonkeyPatch, home: Path, seen: list[Path], raises: Exception | None
) -> None:
    """List every staged copy once the tree is complete, then go on or raise *raises*."""
    real = snapshot_build._refuse_oversized_tree

    def probe(stage: Path, *, max_bytes: int | None = None) -> None:
        seen.extend(_copies(home, live=home / _CRONS_FILE))
        if raises is not None:
            raise raises
        real(stage, max_bytes=max_bytes)

    monkeypatch.setattr(snapshot_build, "_refuse_oversized_tree", probe)


class TestTheBuild:
    def test_the_staged_copy_is_made_under_the_masked_root(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[Path] = []
        _probe_the_build(monkeypatch, home, seen, None)

        assert snap.snapshot_main([str(tmp_path / "out"), *unpinnable_argv()]) == 0

        assert seen, "the build staged no copy of the cron store"
        masked = home / STAGING_DIR_LEAF
        for copy in seen:
            assert copy.is_relative_to(masked), copy
            # A directory cut for this run alone, not the root itself.
            assert copy.relative_to(masked).parts[0].startswith("snapshot-"), copy
        assert not (home / STAGING_DIRNAME).exists()
        assert _copies(home, live=home / _CRONS_FILE) == []
        assert _entries(home, STAGING_DIR_LEAF) == []

    @pytest.mark.parametrize(
        "raises",
        [UnsafeComponentRoot("refused once staged"), RuntimeError("crashed once staged")],
        ids=["refused", "raised"],
    )
    def test_a_build_that_fails_leaves_no_copy(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raises: Exception
    ) -> None:
        seen: list[Path] = []
        _probe_the_build(monkeypatch, home, seen, raises)

        if isinstance(raises, UnsafeComponentRoot):
            assert snap.snapshot_main([str(tmp_path / "out"), *unpinnable_argv()]) == 1
        else:
            with pytest.raises(RuntimeError, match="crashed once staged"):
                snap.snapshot_main([str(tmp_path / "out"), *unpinnable_argv()])

        assert seen and all(c.is_relative_to(home / STAGING_DIR_LEAF) for c in seen), seen
        assert _copies(home, live=home / _CRONS_FILE) == []
        assert _entries(home, STAGING_DIR_LEAF) == []
        assert not list((tmp_path / "out").glob("*.tar.gz*"))

    def test_a_scratch_dir_the_caller_holds_takes_the_tree(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[Path] = []
        _probe_the_build(monkeypatch, home, seen, None)

        with pinned_staging("export-") as (held, _fd):
            snap._build_snapshot(
                home,
                tmp_path / "out",
                "kirocrew-snapshot-20260101T000000Z",
                allow_unpinned=not pinned_fs.supports_pinned_tree_walk(),
                scratch_dir=held,
            )
            assert list(held.iterdir()) == []

        assert seen and all(c.is_relative_to(held) for c in seen), seen
        assert _entries(home, STAGING_DIR_LEAF) == []

    def test_a_run_inside_a_sandbox_stages_in_the_leaf_it_can_write(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Inside the sandbox the masked root is an empty read-only stand-in."""
        monkeypatch.setenv(sandbox_launch_mark.SANDBOX_MARKER, "1")
        seen: list[Path] = []
        _probe_the_build(monkeypatch, home, seen, None)

        assert snap.snapshot_main([str(tmp_path / "out"), *unpinnable_argv()]) == 0

        assert seen and all(c.is_relative_to(home / STAGING_DIRNAME) for c in seen), seen
        assert not (home / STAGING_DIR_LEAF).exists()
        assert _entries(home, STAGING_DIRNAME) == []


@pytest.fixture
def restore_into(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A bundle of *home*, and an empty data home it is restored into."""
    bundle = _make_snapshot(home, tmp_path / "out")
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(fresh))
    return bundle, fresh


def _probe_the_restore(
    monkeypatch: pytest.MonkeyPatch, target: Path, seen: list[Path], *, refuse: bool
) -> None:
    """List every extracted copy before the bundle is installed, then go on or refuse."""
    real = snap._hold_back_executables

    def probe(staged: Path, mc: Path, components: list[str] | None, mode: str, *rest):
        seen.extend(_copies(target))
        if refuse:
            raise OSError(errno.EIO, "refused once extracted")
        return real(staged, mc, components, mode, *rest)

    monkeypatch.setattr(snap, "_hold_back_executables", probe)


def _replace(bundle: Path) -> int:
    return snap.restore_main([str(bundle), "--mode", "replace", "--force", *unpinnable_argv()])


class TestTheRestore:
    def test_the_extracted_copy_is_made_under_the_masked_root(
        self, restore_into: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle, target = restore_into
        seen: list[Path] = []
        _probe_the_restore(monkeypatch, target, seen, refuse=False)

        assert _replace(bundle) == 0

        assert seen, "the restore extracted no copy of the cron store"
        masked = target / STAGING_DIR_LEAF
        for copy in seen:
            assert copy.is_relative_to(masked), copy
            assert copy.relative_to(masked).parts[0].startswith("restore-"), copy
        assert not (target / STAGING_DIRNAME).exists()
        assert _entries(target, STAGING_DIR_LEAF) == []

    def test_a_restore_that_refuses_leaves_no_copy(
        self, restore_into: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle, target = restore_into
        seen: list[Path] = []
        _probe_the_restore(monkeypatch, target, seen, refuse=True)

        assert _replace(bundle) == 1

        assert seen and all(c.is_relative_to(target / STAGING_DIR_LEAF) for c in seen), seen
        assert _copies(target) == []
        assert _entries(target, STAGING_DIR_LEAF) == []
