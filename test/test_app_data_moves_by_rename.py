"""An app's kept ``data/`` moves aside and back by rename, never by a copy.

Windows refuses to rename a folder while a file in it is open in another process
(WinError 5). A copy fallback then deletes the original up to the held file, so most
of ``data/`` survives only in the hidden ``.<name>-data-tmp`` copy. These cases fake
that refusal and check the lifecycle step fails with ``data/`` whole and no copy made.
A reinstall that fails after the move aside puts the kept data back at ``data/``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from app_manager_helpers import app_home_fixture  # noqa: F401 -- requested by name
from app_manager_helpers import _make_app_source

from kiro_crew import atomic_write
from kiro_crew.apps.manager import get_app, install_app, uninstall_app


def _refuse_moving_data_aside(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every rename onto ``.test-app-data-tmp`` fail as a held folder does on Windows."""
    monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
    real_rename = os.rename

    def refused_rename(src, dst, *args, **kwargs):
        if Path(dst).name == ".test-app-data-tmp":
            exc = PermissionError(13, "Access is denied", str(src))
            exc.winerror = 5  # type: ignore[attr-defined]
            raise exc
        return real_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", refused_rename)


@pytest.mark.parametrize("reinstall", [False, True])
def test_kept_data_stays_whole_when_it_cannot_be_moved_aside(
    tmp_path, app_home, monkeypatch, reinstall
):
    """A keep-data uninstall, and a reinstall over kept data, fail with data/ untouched."""
    src = _make_app_source(tmp_path)
    install_app(src)
    data = app_home / "apps" / "test-app" / "data"
    for i in range(3):
        (data / f"note{i}.txt").write_text("keep me", encoding="utf-8")
    if reinstall:
        assert uninstall_app("test-app", keep_data=True).ok
    _refuse_moving_data_aside(monkeypatch)

    result = install_app(src) if reinstall else uninstall_app("test-app", keep_data=True)

    expected = "cannot move the kept data aside" if reinstall else "Stop the app's backend"
    assert not result.ok
    assert expected in result.error
    notes = [(data / f"note{i}.txt").read_text(encoding="utf-8") for i in range(3)]
    assert notes == ["keep me"] * 3
    assert not (app_home / "apps" / ".test-app-data-tmp").exists()
    # A failed uninstall keeps the app installed; a failed reinstall installs nothing.
    assert (get_app("test-app") is None) == reinstall


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root removes read-only entries"
)
def test_a_failed_reinstall_clears_read_only_entries_and_puts_the_kept_data_back(
    tmp_path, app_home
):
    """A read-only entry the source shipped under data/ fails the reinstall, and the
    cleanup must clear it so the kept data goes back to data/, not stay set aside."""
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
    assert not (app_home / "apps" / ".test-app-data-tmp").exists()
