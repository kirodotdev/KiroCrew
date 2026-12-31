"""The screenshot spool never uses a folder another account owns.

The spool is a fixed name in the temp folder, which is shared on Linux, so another
account can create it first, and its owner controls the entries the model reads. The
frames then go to the session's own runtime folder, or the capture degrades to a
tree-only result. A test cannot make a folder another uid owns, so the other account
is stood in for by a process-wide owner check, keyed by inode, that reads the
pre-created folder as foreign.
"""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

import pytest

from kiro_crew.computer_use import service as service_mod
from kiro_crew.computer_use.types import (
    OMITTED_CAPTURE_FAILED,
    SCREENSHOT_DIR_NAME,
    AppRef,
    Snapshot,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX owners; Windows temp is per user")


def _persist() -> Snapshot:
    snap = Snapshot(
        app=AppRef(name="A", pid=1, bundle_id="com.acme.a", window_id=7),
        elements=(),
        captured_at=time.monotonic(),
        image_jpeg=b"\xff\xd8\xff\xd9",
        image_width=1,
        image_height=1,
    )
    return service_mod.ComputerUseService()._persist_image(snap)


@pytest.fixture
def temp_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "shared-tmp"
    root.mkdir()
    monkeypatch.setattr(service_mod.tempfile, "gettempdir", lambda: str(root))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    return root


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "run"
    folder.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(folder))
    return folder


def _squat(spool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pre-create *spool* 0o777 and make the owner check read it as another account's."""
    spool.mkdir()
    # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
    os.chmod(spool, 0o777)  # the fixture: a folder another account left open to all
    foreign = (spool.stat().st_dev, spool.stat().st_ino)
    real = service_mod.platform_compat.stat_owned_by_current_user
    monkeypatch.setattr(
        service_mod.platform_compat,
        "stat_owned_by_current_user",
        lambda st: (st.st_dev, st.st_ino) != foreign and real(st),
    )


def test_a_foreign_spool_moves_the_frames_to_the_runtime_folder(
    temp_root: Path, runtime: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    squatted = temp_root / SCREENSHOT_DIR_NAME
    _squat(squatted, monkeypatch)
    result = _persist()
    assert Path(result.image_path).parent == runtime / SCREENSHOT_DIR_NAME
    assert os.listdir(squatted) == []
    assert stat.S_IMODE(os.stat(runtime / SCREENSHOT_DIR_NAME).st_mode) == 0o700


def test_a_file_at_the_name_moves_the_frames_to_the_runtime_folder(
    temp_root: Path, runtime: Path
) -> None:
    (temp_root / SCREENSHOT_DIR_NAME).write_bytes(b"")
    assert Path(_persist().image_path).parent == runtime / SCREENSHOT_DIR_NAME


@pytest.mark.parametrize("runtime_mode", [None, 0o777], ids=["no-runtime", "shared-runtime"])
def test_a_foreign_spool_with_no_private_runtime_folder_degrades_the_capture(
    temp_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime_mode: int | None
) -> None:
    if runtime_mode is not None:
        shared_run = tmp_path / "shared-run"
        shared_run.mkdir()
        os.chmod(shared_run, runtime_mode)
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(shared_run))
    squatted = temp_root / SCREENSHOT_DIR_NAME
    _squat(squatted, monkeypatch)
    result = _persist()
    assert result.image_path == ""
    assert result.image_omitted == OMITTED_CAPTURE_FAILED
    assert os.listdir(squatted) == []


def test_the_owners_spool_stays_in_the_temp_folder(temp_root: Path, runtime: Path) -> None:
    result = _persist()
    assert Path(result.image_path).parent == temp_root / SCREENSHOT_DIR_NAME
    assert stat.S_IMODE(os.stat(temp_root / SCREENSHOT_DIR_NAME).st_mode) == 0o700
    assert not (runtime / SCREENSHOT_DIR_NAME).exists()
