"""Old versions of ``config.json`` are deleted only once a new one has landed.

A write that fails, is refused, or is killed on the way deletes none, so "nothing was changed"
is true of ``kirocrew config restore``'s list as well. The failures here are real: a folder
that takes no file, and a process that ends in the middle.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from test_config_history import _doc, _gateway_load, _on_disk, _restore, _save, sealed  # noqa: F401

from kiro_crew.cli_config import _config_cmd
from kiro_crew.config import config_history, config_history_writes
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.loader import KiroCrewConfig, config_path, refresh_config_meta_stamp
from kiro_crew.platform_compat import IS_POSIX, effective_uid
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

needs_real_modes = pytest.mark.skipif(
    not IS_POSIX or effective_uid() == 0, reason="root writes to any folder"
)


def _seed(count: int, *, ago: timedelta = timedelta(days=3)) -> list[str]:
    """*count* versions, each in effect for a second, none deleted yet; their ids, newest first."""
    _save(_doc(note="first"))
    folder = config_history.history_dir()
    for copy in config_history.copies():
        copy.path.unlink()
    start = datetime.now(timezone.utc) - ago
    for n in range(count):
        moment = start + timedelta(seconds=n)
        lasted = "-1000000us" if n < count - 1 else ""
        name = (
            f"{moment.strftime('%Y%m%dT%H%M%S%fZ')}{lasted}-{config_history.digest(_doc(note=n))}"
        )
        path = folder / f"{name}.json"
        path.write_text(json.dumps(_doc(note=n)), encoding="utf-8")
        os.utime(path, (moment.timestamp(), moment.timestamp()))
    config_path().write_text(json.dumps(_doc(note=count - 1)), encoding="utf-8")
    lp.record(lp.LEAF_CONFIG, config_path().read_bytes(), strict=False)
    assert len(_ids()) == count
    return _ids()


def _ids() -> list[str]:
    return [copy.digest for copy in config_history.copies()]


@contextlib.contextmanager
def _folder_takes_nothing() -> Iterator[None]:
    folder = config_path().parent
    mode = folder.stat().st_mode & 0o777
    folder.chmod(0o555)
    try:
        yield
    finally:
        folder.chmod(mode)


@needs_real_modes
@pytest.mark.parametrize("nested", [False, True], ids=["emptied", "wrong"])
def test_a_restore_that_cannot_write_keeps_the_version_it_was_to_put_back(
    sealed, capsys, nested  # noqa: F811
) -> None:
    ids = _seed(60)
    wanted = ids[40]
    outside = _doc(note="outside", bots=1) if nested else {}
    config_path().write_text(json.dumps(outside), encoding="utf-8")
    before = config_path().read_bytes()
    with _folder_takes_nothing():
        for _ in range(3):
            with pytest.raises(SystemExit):
                _restore(wanted)
            assert "nothing was changed" in capsys.readouterr().err
            assert config_path().read_bytes() == before
            left = _ids()
            assert set(ids) <= set(left)
            # Tried three times, the file that was to be replaced is held once at most.
            assert len(left) <= 61
    _restore(wanted)
    assert _on_disk() == _doc(note=19)
    assert _ids()[0] == wanted
    assert len(_ids()) < 60


@needs_real_modes
def test_an_ordinary_save_that_cannot_write_deletes_no_version(sealed) -> None:  # noqa: F811
    ids = _seed(60)
    if not sealed:
        config_path().write_text(json.dumps(_doc(note="outside")), encoding="utf-8")
    with _folder_takes_nothing():
        for n in range(3):
            with pytest.raises(OSError):
                _save(_doc(note=f"new {n}"))
    assert set(ids) <= set(_ids())
    assert len(_ids()) == (60 if sealed else 61)
    _save(_doc(note="lands"))
    assert _on_disk() == _doc(note="lands")
    assert len(_ids()) < 60


@needs_real_modes
def test_an_edit_or_a_discard_that_cannot_write_deletes_no_version(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers.config_pending import _config_writer

    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    ids = _seed(60)

    def editor(_editor: str, staged: Path) -> int:
        staged.write_text(json.dumps(_doc(note="edited")), encoding="utf-8")
        return 0

    monkeypatch.setattr("kiro_crew.cli_config._run_editor", editor)
    monkeypatch.setenv("EDITOR", "fake-editor")
    with _folder_takes_nothing(), pytest.raises((OSError, SystemExit)):
        _config_cmd(argparse.Namespace(config_action="edit"))
    assert _ids() == ids
    config_path().write_text(json.dumps(_doc(note="held")), encoding="utf-8")
    for keep_it in (False, True):
        signature = lp.disk_signature(config_path().read_bytes())
        with _folder_takes_nothing(), pytest.raises(OSError):
            _config_writer(lp.LEAF_CONFIG, keep_it, signature)()
        assert set(ids) <= set(_ids())


def test_a_refused_write_deletes_no_version(sealed) -> None:  # noqa: F811
    from kiro_crew.config.loader import ConfigWriteRefused

    ids = _seed(60)
    with pytest.raises(ConfigWriteRefused):
        _save(_doc(bots=0))
    assert _ids() == ids


def test_a_version_that_cannot_be_kept_deletes_none(sealed, monkeypatch) -> None:  # noqa: F811
    ids = _seed(60)

    def no_space(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(config_history, "atomic_write", no_space)
    _save(_doc(note="lands"))
    assert _on_disk() == _doc(note="lands")
    assert _ids() == ids


@pytest.mark.parametrize("ago", [timedelta(days=3), timedelta(hours=2)], ids=["old", "new"])
def test_the_upgrade_a_command_does_first_leaves_the_version_to_put_back(
    sealed, ago  # noqa: F811
) -> None:
    """A real ``kirocrew config restore ID`` over an emptied file: its own start fills it in."""
    ids = _seed(260, ago=ago)
    config_path().write_text("{}", encoding="utf-8")
    if sealed:
        lp.record(lp.LEAF_CONFIG, b"{}", strict=False)
    wanted = ids[210]
    KiroCrewConfig.load()
    assert _on_disk() != {}  # that write landed
    assert set(ids) <= set(_ids())
    _restore(wanted)
    assert _on_disk() == _doc(note=49)
    assert len(_ids()) <= 200


def test_the_version_stamp_at_a_start_and_its_load_delete_none(sealed) -> None:  # noqa: F811
    ids = _seed(60)
    KiroCrewConfig.load()  # as the start does: a file of an older release is brought up to date
    old = {**_on_disk(), "meta": {"lastTouchedVersion": "0.0.1"}}
    config_path().write_text(json.dumps(old), encoding="utf-8")
    lp.record(lp.LEAF_CONFIG, config_path().read_bytes(), strict=False)
    assert refresh_config_meta_stamp()
    _gateway_load()
    assert set(ids) <= set(_ids())


def test_the_start_deletes_none_and_a_load_of_a_new_file_does(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    ids = _seed(60)
    config_path().write_text(json.dumps(_doc(note="outside")), encoding="utf-8")
    config_history_writes.keep_loaded_config(config_path().read_bytes(), at_start=True)
    assert _ids()[1:] == ids
    config_path().write_text(json.dumps(_doc(note="outside again")), encoding="utf-8")
    _gateway_load()
    assert len(_ids()) < 60


def test_a_half_written_file_in_place_deletes_none(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    ids = _seed(60)
    config_path().write_bytes(b"{broken")
    config_history_writes.keep_loaded_config(b"{broken")
    assert _ids() == ids


def test_a_load_that_did_not_get_the_lock_deletes_none(monkeypatch) -> None:
    """A save may be on its way then, and may still fail."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    ids = _seed(60)

    @contextlib.contextmanager
    def held_by_another(_path):
        yield False

    monkeypatch.setattr("kiro_crew.config.loader_document.try_config_write_lock", held_by_another)
    monkeypatch.setattr(
        config_history_writes, "_KEEP_LOCK_WAIT_SECS", 0
    )  # flake-ok: no wait at all, not a margin
    config_history_writes.keep_loaded_config(json.dumps(_doc(note="read")).encode())
    assert set(ids) <= set(_ids())


@needs_real_modes
def test_after_many_failures_the_next_landed_save_goes_back_to_the_limit(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    ids = _seed(300, ago=timedelta(hours=2))
    with _folder_takes_nothing(), pytest.raises(OSError):
        _save(_doc(note="does not land"))
    assert _ids() == ids
    _save(_doc(note="lands"))
    assert len(_ids()) == 200


_KILLED = """
import os, sys
from kiro_crew.config import config_history, loosening_provenance as lp
from kiro_crew.config.loader import config_path, update_config_locked
lp.enforcement_active = lambda: sys.argv[1] == "sealed"
if sys.argv[2] == "before the file":
    from kiro_crew.config import loader
    loader.atomic_write = lambda *a, **k: os._exit(9)
else:
    config_history.prune = lambda: os._exit(9)
update_config_locked(config_path(), mutate=lambda current: {**current, "note": "killed"})
"""


@pytest.mark.parametrize("moment", ["before the file", "after the file"])
def test_a_process_killed_during_a_save_deletes_none(
    sealed, moment, tmp_path  # noqa: F811
) -> None:
    ids = _seed(60)
    source = str(Path(config_history.__file__).parents[2])
    child = subprocess.run(
        [sys.executable, "-c", _KILLED, "sealed" if sealed else "open", moment],
        env={**os.environ, "PYTHONPATH": source},
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert child.returncode == 9, child.stderr
    assert set(ids) <= set(_ids())
    assert _on_disk()["note"] == ("killed" if moment == "after the file" else 59)
