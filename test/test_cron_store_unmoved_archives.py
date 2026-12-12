"""Backups and imports on a home whose old-location cron store could not be moved.

The move needs the store lock. While it fails, the jobs still sit at the top of the data
home: a snapshot or export must carry them from there, and a restore or import must not
install a second store beside them.
"""

from __future__ import annotations

import json
import tarfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_snapshot import _make_snapshot, _setup_fake_kirocrew, unpinnable_argv

from kiro_crew import portability
from kiro_crew import snapshot as snap
from kiro_crew.cron_service import store_location
from kiro_crew.cron_service.store import STORE_DIR


@pytest.fixture
def unmoved_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    _setup_fake_kirocrew(home)
    # An old-layout home: the jobs at the top, no store directory, no marker.
    for leftover in (home / STORE_DIR).glob("*"):
        leftover.unlink()
    if (home / STORE_DIR).exists():
        (home / STORE_DIR).rmdir()
    (home / "crons.json").write_text(json.dumps({"jobs": [{"id": "j1"}]}), encoding="utf-8")

    @contextmanager
    def _held(*_args: object, **_kwargs: object):
        raise TimeoutError("the store lock is held")
        yield

    monkeypatch.setattr(store_location, "cron_store_lock", _held)
    return home


def test_a_snapshot_carries_the_jobs_from_the_old_location(
    unmoved_home: Path, tmp_path: Path
) -> None:
    tarball = _make_snapshot(unmoved_home, tmp_path / "out")

    with tarfile.open(tarball) as tf:
        member = next(n for n in tf.getnames() if n.endswith("/crons.json"))
        extracted = tf.extractfile(member)
        assert extracted is not None
        assert json.loads(extracted.read())["jobs"][0]["id"] == "j1"
    assert (unmoved_home / "crons.json").is_file()


def test_an_export_carries_the_jobs_from_the_old_location(unmoved_home: Path) -> None:
    import io

    data, _manifest = portability.create_export_zip()

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        member = next(n for n in zf.namelist() if n.endswith("/crons.json"))
        assert json.loads(zf.read(member))["jobs"][0]["id"] == "j1"


def test_an_import_is_refused_while_the_old_location_store_is_unmoved(
    unmoved_home: Path, tmp_path: Path
) -> None:
    archive = tmp_path / "imp.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("snap/crons.json", json.dumps({"jobs": [{"id": "other"}]}))

    with pytest.raises(ValueError, match="could not be moved"):
        portability.apply_import_zip(archive)

    assert not (unmoved_home / STORE_DIR / "crons.json").exists()


def test_a_restore_is_refused_while_the_old_location_store_is_unmoved(
    unmoved_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tarball = _make_snapshot(unmoved_home, tmp_path / "out")

    code = snap.restore_main([str(tarball), "--mode", "replace", "--force", *unpinnable_argv()])

    assert code == 1
    assert "could not be moved" in capsys.readouterr().err
    assert not (unmoved_home / STORE_DIR / "crons.json").exists()


@pytest.fixture
def moved_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    _setup_fake_kirocrew(home)
    (home / STORE_DIR).mkdir(exist_ok=True)
    (home / STORE_DIR / "crons.json").write_text(
        json.dumps({"jobs": [{"id": "live"}]}), encoding="utf-8"
    )
    return home


def _bundle_with_a_file_named_like_the_store_directory(src: Path, out: Path) -> Path:
    """A snapshot whose ``cron-store`` is a regular file, so ``crons.json`` cannot move in."""
    root = "kirocrew-snapshot-20260101T000000Z"
    payload = src / root
    payload.mkdir(parents=True)
    (payload / "MANIFEST.json").write_text(json.dumps({"version": 2}), encoding="utf-8")
    (payload / "crons.json").write_text(json.dumps({"jobs": [{"id": "bundled"}]}), "utf-8")
    (payload / STORE_DIR).write_text("not a directory", encoding="utf-8")
    out.mkdir(parents=True, exist_ok=True)
    bundle = out / f"{root}.tar.gz"
    with tarfile.open(bundle, "w:gz") as tf:
        tf.add(str(payload), arcname=root)
    return bundle


def test_a_restore_whose_bundle_cannot_place_its_jobs_is_refused(
    moved_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = (moved_home / STORE_DIR / "crons.json").read_bytes()
    bundle = _bundle_with_a_file_named_like_the_store_directory(tmp_path / "src", tmp_path / "out")

    code = snap.restore_main([str(bundle), "--mode", "replace", "--force", *unpinnable_argv()])

    assert code == 1
    assert "could not be placed" in capsys.readouterr().err
    assert (moved_home / STORE_DIR / "crons.json").read_bytes() == before


def test_an_import_whose_archive_cannot_place_its_jobs_is_refused(
    moved_home: Path, tmp_path: Path
) -> None:
    before = (moved_home / STORE_DIR / "crons.json").read_bytes()
    archive = tmp_path / "imp.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("snap/crons.json", json.dumps({"jobs": [{"id": "bundled"}]}))
        zf.writestr(f"snap/{STORE_DIR}", "not a directory")

    with pytest.raises(ValueError, match="could not be placed"):
        portability.apply_import_zip(archive)

    assert (moved_home / STORE_DIR / "crons.json").read_bytes() == before


def test_a_memory_only_import_is_not_refused_while_the_old_store_is_unmoved(
    unmoved_home: Path, tmp_path: Path
) -> None:
    archive = tmp_path / "memory.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("snap/crons.json", json.dumps({"jobs": [{"id": "other"}]}))

    summary = portability.apply_import_zip(archive, memory_only=True)

    assert summary.get("components") == ["memory"]
    assert (unmoved_home / "crons.json").is_file()
    assert not (unmoved_home / STORE_DIR / "crons.json").exists()


def test_a_restore_of_other_components_is_not_refused_while_the_old_store_is_unmoved(
    unmoved_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tarball = _make_snapshot(unmoved_home, tmp_path / "out")

    code = snap.restore_main(
        [str(tarball), "--mode", "merge", "--components", "memory", *unpinnable_argv()]
    )

    assert code == 0, capsys.readouterr()
    assert (unmoved_home / "crons.json").is_file()
    assert not (unmoved_home / STORE_DIR / "crons.json").exists()
