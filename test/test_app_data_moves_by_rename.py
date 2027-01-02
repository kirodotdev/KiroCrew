"""An install over kept data and a keep-data uninstall need no rename of ``data/``.

Windows refuses to rename a folder while a file in it is open in another process
(WinError 5), so these cases fake that refusal for ``data/`` and both steps still work.
An older version set ``data/`` aside as ``.<name>-data-tmp``; a copy one of its killed
steps left there goes back by rename, never by a copy, and a refused one stays whole.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from app_manager_helpers import app_home_fixture  # noqa: F401 -- requested by name
from app_manager_helpers import _make_app_source

from kiro_crew import atomic_write
from kiro_crew.apps.manager import get_app, install_app, uninstall_app
from kiro_crew.apps.manager_records import UPDATE_STAGING_DIRNAME


def _refuse_renaming_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every rename from or to ``data`` fail as a held folder does on Windows."""
    monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
    for fn in ("rename", "replace"):
        real = getattr(os, fn)

        def refused(src, dst, *args, _real=real, **kwargs):
            if "data" in (Path(src).name, Path(dst).name):
                exc = PermissionError(13, "Access is denied", str(src))
                exc.winerror = 5  # type: ignore[attr-defined]
                raise exc
            return _real(src, dst, *args, **kwargs)

        monkeypatch.setattr(os, fn, refused)


def test_data_held_open_stops_neither_the_uninstall_nor_the_reinstall(
    tmp_path, app_home, monkeypatch
):
    src = _make_app_source(tmp_path)
    assert install_app(src).ok
    note = app_home / "apps" / "test-app" / "data" / "note.txt"
    note.write_text("keep me", encoding="utf-8")
    _refuse_renaming_data(monkeypatch)

    result = uninstall_app("test-app", keep_data=True)
    assert result.ok, result.error
    assert note.read_text(encoding="utf-8") == "keep me"
    result = install_app(src)
    assert result.ok, result.error
    assert note.read_text(encoding="utf-8") == "keep me"
    assert get_app("test-app") is not None


@pytest.mark.parametrize("step", ["install", "uninstall"])
@pytest.mark.parametrize("refused", [False, True])
def test_data_an_older_version_left_aside_goes_back_or_stays_whole(
    tmp_path, app_home, monkeypatch, step, refused
):
    src = _make_app_source(tmp_path)
    assert install_app(src).ok
    dest = app_home / "apps" / "test-app"
    (dest / "data" / "note.txt").write_text("keep me", encoding="utf-8")
    aside = dest.parent / ".test-app-data-tmp"
    if step == "install":
        assert uninstall_app("test-app", keep_data=True).ok
    atomic_write.rename_with_retry(dest / "data", aside)

    with monkeypatch.context() as patch:
        if refused:
            _refuse_renaming_data(patch)
        result = install_app(src) if step == "install" else uninstall_app("test-app")

    assert result.ok is not refused, result.error
    holds = aside if refused else dest / "data"
    assert (holds / "note.txt").read_text(encoding="utf-8") == "keep me"
    assert aside.exists() is refused
    # A failed uninstall keeps the app installed; a failed install installs nothing.
    assert (get_app("test-app") is not None) is ((step == "install") is not refused)


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root removes read-only entries"
)
def test_a_failed_reinstall_clears_read_only_entries_and_leaves_the_kept_data(tmp_path, app_home):
    """A read-only entry the source shipped under data/ fails the reinstall, and the
    cleanup must clear it from the staging folder, with the kept data untouched."""
    assert install_app(_make_app_source(tmp_path)).ok
    data = app_home / "apps" / "test-app" / "data"
    (data / "note.txt").write_text("keep me", encoding="utf-8")
    assert uninstall_app("test-app", keep_data=True).ok
    src2 = _make_app_source(tmp_path / "src2")
    locked = src2 / "data" / "locked"
    locked.mkdir(parents=True)
    (locked / "seed.txt").write_text("shipped", encoding="utf-8")
    (locked / "seed.txt").chmod(0o400)
    locked.chmod(0o500)
    try:
        result = install_app(src2)
    finally:
        locked.chmod(0o700)
        (locked / "seed.txt").chmod(0o600)

    assert not result.ok
    assert "failed to copy app files" in result.error, result.error
    assert (data / "note.txt").read_text(encoding="utf-8") == "keep me"
    assert list((app_home / "apps" / UPDATE_STAGING_DIRNAME).iterdir()) == []
