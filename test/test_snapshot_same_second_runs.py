"""Two ``kirocrew snapshot`` runs that start in the same second, into one directory.

The bundle name carries a one-second UTC stamp. Two runs started in the same second
(two schedules that both fire at 03:00:00, say a memory-only one and a full one) must
each write their own temporary tarball and publish without replacing the other's
bundle: both end with exit 0, and both bundles read back whole. A regular file named
as the output directory is refused before anything is staged.

Driven through the real entry point (``kiro_crew.cli.main``) in this test's own data
home. Nothing is timed: the stamp is frozen, and the second run is started from inside
the first run's tar write (its member filter). That is the moment two real runs overlap.
Counted: runs that raised, bundles published, and bundles that read back whole.
"""

from __future__ import annotations

import contextlib
import errno
import io
import os
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from snapshot_helpers import _no_gateway  # noqa: F401 - autouse fixture
from snapshot_helpers import unpinnable_argv

from conftest import requires_symlinks
from kiro_crew import cli, snapshot, snapshot_build
from kiro_crew.config import loader as loader_mod

_FROZEN = datetime(2026, 12, 7, 3, 0, 0, tzinfo=timezone.utc)


class _SameSecond(datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: ANN001, ANN206 - datetime's own signature
        return _FROZEN if tz is not None else _FROZEN.replace(tzinfo=None)


def _main(monkeypatch: pytest.MonkeyPatch, *argv: str) -> object:
    """Run ``kirocrew <argv>``; the exit status, or the exception it raised."""
    argv = (*argv, *unpinnable_argv())
    monkeypatch.setattr(cli.sys, "argv", ["kirocrew", *argv])
    loader_mod._invalidate_config_cache()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main()
    except SystemExit as exc:
        return exc.code or 0
    except Exception as exc:  # noqa: BLE001 - what a person sees as a traceback
        return exc
    return 0


def _reads_back(bundle: Path) -> bool:
    try:
        with tarfile.open(bundle) as tf:
            for member in tf:
                if member.isfile():
                    with tf.extractfile(member) as handle:  # type: ignore[union-attr]
                        handle.read()
    except (tarfile.TarError, OSError, EOFError):
        return False
    return True


def _no_link(*_args: object, **_kwargs: object) -> None:
    raise PermissionError(errno.EPERM, "hard links are not supported")


def _take_publish_tier(monkeypatch: pytest.MonkeyPatch, tier: str) -> None:
    """Make the host offer only *tier* and the ones after it (exFAT and the like)."""
    if tier in ("hard-link", "claimed-rename"):
        monkeypatch.setattr(snapshot_build.platform_compat, "RENAME_NOREPLACE_AVAILABLE", False)
    if tier == "claimed-rename":
        monkeypatch.setattr(snapshot_build.os, "link", _no_link)


@pytest.mark.parametrize(
    ("files", "tier"),
    [(20, "default"), (200, "default"), (20, "hard-link"), (20, "claimed-rename")],
)
def test_two_runs_in_the_same_second_both_publish_a_bundle_that_reads_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: int, tier: str
) -> None:
    home = tmp_path / "home"
    workspace = home / "workspace"
    workspace.mkdir(parents=True)
    for n in range(files):
        (workspace / f"note-{n}.md").write_text(f"note {n}\n" * 200, encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    out = tmp_path / "snapshots"
    monkeypatch.setattr(snapshot, "datetime", _SameSecond)
    _take_publish_tier(monkeypatch, tier)

    outcomes: list[object] = []
    real_filter = snapshot_build._data_filter
    started = False
    seen = 0

    def _filter_and_overlap(info: tarfile.TarInfo, *rest: object) -> tarfile.TarInfo | None:
        nonlocal started, seen
        seen += 1
        # Half-way through the first run's members, so part of its tarball is on disk.
        if not started and seen > files // 2:
            started = True
            # The second run starts while the first is still writing its tarball.
            outcomes.append(_main(monkeypatch, "snapshot", str(out), "--components", "workspace"))
        return real_filter(info, *rest)

    monkeypatch.setattr(snapshot_build, "_data_filter", _filter_and_overlap)
    outcomes.append(_main(monkeypatch, "snapshot", str(out)))

    bundles = sorted(out.glob("kirocrew-snapshot-*.tar.gz"))
    raised = [o for o in outcomes if isinstance(o, BaseException)]
    unreadable = [b.name for b in bundles if not _reads_back(b)]
    assert started
    counts = {
        "runs_that_raised": len(raised),
        "exit_statuses": [
            o if not isinstance(o, BaseException) else type(o).__name__ for o in outcomes
        ],
        "bundles_published": len(bundles),
        "bundles_unreadable": len(unreadable),
    }
    # Both runs end with exit 0 and no traceback, and neither bundle replaces or
    # damages the other: both are kept, as `newest_first`'s same-second tie-break
    # expects.
    assert counts == {
        "runs_that_raised": 0,
        "exit_statuses": [0, 0],
        "bundles_published": 2,
        "bundles_unreadable": 0,
    }, f"{counts}; raised: {raised!r}"


@pytest.mark.parametrize("below", ["", "sub"], ids=["the-file", "a-path-under-it"])
def test_a_file_as_the_output_directory_is_refused_before_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, below: str
) -> None:
    home = tmp_path / "home"
    (home / "workspace").mkdir(parents=True)
    (home / "workspace" / "note.md").write_text("note\n", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    target = tmp_path / "backup.tar.gz"
    target.write_bytes(b"kept")
    builds: list[Path] = []
    real_build = snapshot._build_snapshot

    def _counting_build(mc: Path, out: Path, *args: object, **kwargs: object) -> Path:
        builds.append(out)
        return real_build(mc, out, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(snapshot, "_build_snapshot", _counting_build)
    outcome = _main(monkeypatch, "snapshot", str(target / below) if below else str(target))
    assert outcome == 1, f"expected a one-line refusal, got {outcome!r}"
    assert builds == [], "the refusal came after staging started"
    assert target.read_bytes() == b"kept"


@requires_symlinks
@pytest.mark.parametrize("tier", ["default", "hard-link", "claimed-rename"])
def test_a_symlink_swapped_in_for_the_temporary_is_published_as_the_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    secret = tmp_path / "hidden" / ".env"
    secret.parent.mkdir()
    secret.write_text("TOKEN=1\n", encoding="utf-8")
    out = tmp_path / "snapshots"
    out.mkdir()
    tmp = out / ".kirocrew-snapshot-x.tmp"
    tmp.symlink_to(secret)
    _take_publish_tier(monkeypatch, tier)

    published = snapshot_build._publish_without_replacing(tmp, out, "kirocrew-snapshot-x")

    # Published as the entry it is: reading it still goes through the link, so a
    # sandbox mask on the hidden file holds, and no second name for its inode exists.
    assert published.is_symlink()
    assert secret.stat().st_nlink == 1


@requires_symlinks
@pytest.mark.parametrize("tier", ["default", "hard-link", "claimed-rename"])
def test_an_output_folder_that_is_a_symlink_still_gets_the_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    disk = tmp_path / "backup-disk"
    disk.mkdir()
    out = tmp_path / "backups"
    out.symlink_to(disk, target_is_directory=True)
    tmp = out / ".kirocrew-snapshot-x.tmp"
    tmp.write_bytes(b"bundle")
    _take_publish_tier(monkeypatch, tier)

    published = snapshot_build._publish_without_replacing(tmp, out, "kirocrew-snapshot-x")

    assert published == out / "kirocrew-snapshot-x.tar.gz"
    assert (disk / "kirocrew-snapshot-x.tar.gz").read_bytes() == b"bundle"
    assert not tmp.exists()


@requires_symlinks
@pytest.mark.parametrize("tier", ["default", "hard-link", "claimed-rename"])
def test_a_symlink_planted_at_the_bundle_name_is_neither_replaced_nor_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"kept")
    out = tmp_path / "snapshots"
    out.mkdir()
    planted = out / "kirocrew-snapshot-x.tar.gz"
    planted.symlink_to(victim)
    tmp = out / ".kirocrew-snapshot-x.tmp"
    tmp.write_bytes(b"bundle")
    _take_publish_tier(monkeypatch, tier)

    published = snapshot_build._publish_without_replacing(tmp, out, "kirocrew-snapshot-x")

    assert published == out / "kirocrew-snapshot-x-2.tar.gz"
    assert published.read_bytes() == b"bundle"
    assert planted.is_symlink() and victim.read_bytes() == b"kept"


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root ignores directory modes")
@pytest.mark.parametrize("tier", ["default", "hard-link", "claimed-rename"])
def test_an_output_folder_without_read_permission_still_gets_the_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    out = tmp_path / "drop-box"
    out.mkdir()
    tmp = out / ".kirocrew-snapshot-x.tmp"
    tmp.write_bytes(b"bundle")
    _take_publish_tier(monkeypatch, tier)
    out.chmod(0o300)  # write and search only, as a drop box is
    try:
        published = snapshot_build._publish_without_replacing(tmp, out, "kirocrew-snapshot-x")
    finally:
        out.chmod(0o700)

    assert published == out / "kirocrew-snapshot-x.tar.gz"
    assert published.read_bytes() == b"bundle"
    assert not tmp.exists()


def test_an_empty_claim_left_by_a_killed_run_is_not_counted_as_a_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / "workspace").mkdir(parents=True)
    (home / "workspace" / "note.md").write_text("note\n", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    out = tmp_path / "snapshots"
    out.mkdir()
    older = out / "kirocrew-snapshot-20261201T030000Z.tar.gz"
    with tarfile.open(older, "w:gz"):
        pass
    # What a run killed between its exclusive claim and its rename leaves behind.
    claim = out / "kirocrew-snapshot-20261206T030000Z.tar.gz"
    claim.touch()
    monkeypatch.setattr(snapshot, "datetime", _SameSecond)

    assert _main(monkeypatch, "snapshot", str(out), "--keep", "2") == 0

    # The new bundle and the older real one fill the two slots; the claim takes none.
    assert older.exists()
    assert claim.exists() and claim.stat().st_size == 0
    listed = io.StringIO()
    monkeypatch.setattr(cli.sys, "argv", ["kirocrew", "snapshot", str(out), "--list"])
    with contextlib.redirect_stdout(listed):
        with contextlib.suppress(SystemExit):
            cli.main()
    assert claim.name not in listed.getvalue()
    assert older.name in listed.getvalue()
