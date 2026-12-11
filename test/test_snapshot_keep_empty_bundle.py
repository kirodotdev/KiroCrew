"""``kirocrew snapshot --keep N`` never prunes for a bundle that carries no data.

A run whose data home holds nothing the selected components carry writes a bundle with
only its ``MANIFEST.json``. A scheduled ``kirocrew snapshot /backups --keep 7`` writes
that when it reads the wrong data home: a cron line lacks the ``KIROCREW_HOME`` the
person's shell profile sets, and ``config_dir()`` creates the default home empty. Such a
run printed "Snapshot created", exited 0, and the prune counted the empty bundle as the
newest backup, deleting a real one every night. Now it prunes nothing, says the bundle
carries no data and names the data home it read; a run that carries data prunes as before.

Bundles are counted in the output folder and their members read back; nothing waits on a
clock. Older bundles get older stamps by name, the order ``--keep`` uses, and the run's
clock steps one second per call so two runs never share a bundle name.
"""

from __future__ import annotations

import itertools
import json
import tarfile
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

import pytest
from snapshot_helpers import unpinnable_argv

from kiro_crew import sandbox_launch_mark
from kiro_crew import snapshot as snap

_OLDER = "kirocrew-snapshot-20200101T000000Z.tar.gz"
_NO_DATA = "carries no data"


@pytest.fixture(autouse=True)
def clock(_floor_monkeypatch):
    ticks = itertools.count()

    class _OneSecondPerCall(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=next(ticks))

    _floor_monkeypatch.setattr(snap, "datetime", _OneSecondPerCall)


@pytest.fixture
def real_home(tmp_path: Path) -> Path:
    home = tmp_path / "real-home"
    (home / "workspace").mkdir(parents=True)
    (home / "workspace" / "notes.md").write_text("the person's work\n", encoding="utf-8")
    (home / "config.json").write_text("{}\n", encoding="utf-8")
    return home


@pytest.fixture
def out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # A run from a sandboxed shell would record the masked leaves as omissions.
    monkeypatch.delenv(sandbox_launch_mark.SANDBOX_MARKER, raising=False)
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    d = tmp_path / "backups"
    d.mkdir()
    return d


def _run(home: Path, out: Path, monkeypatch: pytest.MonkeyPatch, *extra: str) -> int:
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    return snap.snapshot_main([str(out), *extra, *unpinnable_argv()])


def _bundles(out: Path) -> list[Path]:
    return sorted(out.glob("kirocrew-snapshot-*.tar.gz"))


def _data_members(bundle: Path) -> list[str]:
    """Regular-file members other than the root manifest and an empty grants document.

    ``tag-grants-carried.json`` is written even when it carries nothing; read here with
    plain ``json``, it counts only when its ``grants`` is not exactly ``{}``.
    """
    names = []
    with tarfile.open(bundle) as tf:
        for m in tf:
            rel = PurePosixPath(m.name).parts[1:]
            if not m.isfile() or rel in ((), ("MANIFEST.json",)):
                continue
            if rel == ("tag-grants-carried.json",):
                handle = tf.extractfile(m)
                assert handle is not None
                if json.loads(handle.read()).get("grants") == {}:
                    continue
            names.append(m.name)
    return names


def _older_bundle(home: Path, out: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One real bundle of *home*, moved into *out* under the oldest stamp."""
    staging = out.parent / "staging"
    staging.mkdir()
    assert _run(home, staging, monkeypatch) == 0
    (written,) = _bundles(staging)
    return written.rename(out / _OLDER)


@pytest.mark.parametrize("made", [False, True], ids=["missing-home", "empty-home"])
def test_an_empty_run_keeps_the_bundle_that_holds_data(
    made, real_home, out, tmp_path, monkeypatch, capsys
):
    real = _older_bundle(real_home, out, monkeypatch)
    assert _data_members(real), "the older bundle must hold the person's data"
    wrong = tmp_path / "wrong-home"
    if made:
        wrong.mkdir()
    capsys.readouterr()

    assert _run(wrong, out, monkeypatch, "--keep", "1") == 0

    printed = capsys.readouterr().out
    (new,) = [b for b in _bundles(out) if b != real]
    assert _data_members(new) == []
    assert real.is_file(), f"--keep 1 pruned the only bundle holding data:\n{printed}"
    assert "Pruned" not in printed
    assert "✅ Snapshot created" not in printed
    assert _NO_DATA in printed and str(wrong.resolve()) in printed, printed
    assert "set KIROCREW_HOME" in printed and "was left out" not in printed
    assert "uncertified for sharing" in printed, f"the credential notice is gone:\n{printed}"


def test_a_selection_with_nothing_to_carry_keeps_the_complete_bundle(
    real_home, out, monkeypatch, capsys
):
    real = _older_bundle(real_home, out, monkeypatch)
    capsys.readouterr()

    assert _run(real_home, out, monkeypatch, "--components", "skills", "--keep", "1") == 0

    printed = capsys.readouterr().out
    assert real.is_file(), printed
    assert len(_bundles(out)) == 2
    assert _NO_DATA in printed


def test_empty_runs_prune_nothing_until_a_run_carries_data(
    real_home, out, tmp_path, monkeypatch, capsys
):
    wrong = tmp_path / "wrong-home"
    _older_bundle(wrong, out, monkeypatch)
    for _ in range(2):
        assert _run(wrong, out, monkeypatch, "--keep", "1") == 0
    assert len(_bundles(out)) == 3, "an empty run pruned a bundle"
    capsys.readouterr()

    assert _run(real_home, out, monkeypatch, "--keep", "1") == 0

    printed = capsys.readouterr().out
    (left,) = _bundles(out)
    assert _data_members(left), printed
    assert printed.count("Pruned:") == 3
    assert "✅ Snapshot created" in printed and _NO_DATA not in printed


def test_a_run_with_data_still_prunes_by_age(real_home, out, monkeypatch, capsys):
    older = _older_bundle(real_home, out, monkeypatch)
    capsys.readouterr()

    assert _run(real_home, out, monkeypatch, "--keep", "1") == 0

    printed = capsys.readouterr().out
    assert not older.exists()
    assert f"Pruned: {_OLDER}" in printed
    assert "✅ Snapshot created" in printed and _NO_DATA not in printed
    assert len(_bundles(out)) == 1


def test_an_unreadable_older_bundle_is_kept_by_an_empty_run(out, tmp_path, monkeypatch):
    unreadable = out / _OLDER
    unreadable.write_bytes(b"not a tarball")

    assert _run(tmp_path / "wrong-home", out, monkeypatch, "--keep", "1") == 0

    assert unreadable.is_file()


def test_an_empty_sandboxed_run_keeps_its_omission_exit_and_prunes_nothing(
    real_home, out, tmp_path, monkeypatch, capsys
):
    """The mask shows an empty ``crew-teams``: an omission, and a bundle with no data."""
    real = _older_bundle(real_home, out, monkeypatch)
    wrong = tmp_path / "wrong-home"
    (wrong / "crew-teams").mkdir(parents=True)
    monkeypatch.setenv(sandbox_launch_mark.SANDBOX_MARKER, "1")
    capsys.readouterr()

    assert _run(wrong, out, monkeypatch, "--keep", "1", "--strict") == snap.EXIT_INCOMPLETE

    printed = capsys.readouterr().out
    assert real.is_file(), printed
    assert "Pruned" not in printed and _NO_DATA in printed
    # Both causes are named: the omission, and a data home that may be the wrong one.
    assert "was left out" in printed and "set KIROCREW_HOME" in printed, printed


def test_an_unreadable_carried_document_prunes_nothing(real_home, out, tmp_path, monkeypatch):
    """Doubt about this run's own grants document keeps the older bundles."""
    from kiro_crew import snapshot_build

    real = _older_bundle(real_home, out, monkeypatch)

    def _write_garbage(mc, stage, record_skip):
        (stage / snap._CARRIED_DOCUMENT_COMPONENTS["tag-grants"]).write_text("not json")

    monkeypatch.setattr(snapshot_build, "stage_carried_grants", _write_garbage)

    assert _run(tmp_path / "wrong-home", out, monkeypatch, "--keep", "1") == 0

    assert real.is_file()
    assert len(_bundles(out)) == 2


def test_a_corrupt_read_back_prunes_nothing(real_home, out, monkeypatch, capsys):
    real = _older_bundle(real_home, out, monkeypatch)
    capsys.readouterr()

    def _corrupt(archive):
        raise zlib.error("invalid stored block lengths")

    monkeypatch.setattr(snap, "_bundle_carries_data", _corrupt)

    assert _run(real_home, out, monkeypatch, "--keep", "1") == 1

    printed = capsys.readouterr().out
    assert real.is_file()
    assert "could not be read back" in printed and "nothing was pruned" in printed
