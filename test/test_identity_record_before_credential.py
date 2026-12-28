"""The gateway's identity record is on disk before its credential.

Every CLI command that sends the owner secret checks the peer it reached against
``run/gateway-<port>.pid`` and its ``.start`` token, and refuses when the record
is missing. ``write_marker`` runs after READY, so the credential publication
writes the record first, before a command run right after READY can look for it.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest

from kiro_crew.dashboard import server as dashboard_server
from kiro_crew.instances import run_marker


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "_config_dir_memo", None, raising=False)
    monkeypatch.setattr(run_marker, "_PUBLISHED_LISTENERS", {}, raising=True)
    return tmp_path


def _publish(home: Path, port: int = 5476) -> None:
    with mock.patch.object(dashboard_server, "_live_sibling_port", return_value=None):
        dashboard_server._write_instance_credentials(
            home / ".local_secret", port, "127.0.0.1", "mine"
        )


def test_publication_writes_the_pid_record_before_any_credential(home: Path) -> None:
    seen: list[tuple[str, bool]] = []
    real = dashboard_server._write_secret_file

    def record(path: Path, value: str) -> None:
        pid_file = run_marker.pid_path(5476)
        had = pid_file.exists() and run_marker._start_path_for(pid_file).exists()
        seen.append((Path(path).name, had))
        real(path, value)

    with mock.patch.object(dashboard_server, "_write_secret_file", side_effect=record):
        _publish(home)

    assert seen and all(had_record for _name, had_record in seen), seen
    assert run_marker.read_pid_record_path(run_marker.pid_path(5476)) == (
        os.getpid(),
        run_marker.pid_start_token(os.getpid()),
    )


def test_write_marker_after_ready_keeps_the_same_record(home: Path) -> None:
    _publish(home)
    before = run_marker.read_pid_record_path(run_marker.pid_path(5476))
    run_marker.write_marker(5476)
    assert run_marker.read_pid_record_path(run_marker.pid_path(5476)) == before
    assert run_marker.marker_path(5476).exists()


def test_a_successor_record_is_not_overwritten(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pid_file = run_marker.pid_path(5476)
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text("424242\n", encoding="utf-8")
    run_marker._start_path_for(pid_file).write_text("live-token\n", encoding="utf-8")
    real_token = run_marker.pid_start_token
    monkeypatch.setattr(run_marker.platform_compat, "pid_exists", lambda pid: True)
    # macOS reads a pid with no process behind it as exited, so the fake
    # live successor must be faked as running too.
    monkeypatch.setattr(run_marker.platform_compat, "pid_is_zombie", lambda pid: False)
    monkeypatch.setattr(
        run_marker,
        "pid_start_token",
        lambda pid: "live-token" if pid == 424242 else real_token(pid),
    )

    _publish(home)

    assert run_marker.read_pid_record_path(pid_file) == (424242, "live-token")
    # A decline does not stop the boot, as write_marker's own decline does not:
    # the other gateway's record is not this process's to replace.
    assert run_marker.read_secret(5476) == "mine"


def test_no_lock_means_no_record(home: Path) -> None:
    @contextlib.contextmanager
    def unavailable(port: int, path: Path | None = None) -> Iterator[bool]:
        yield False

    with mock.patch.object(run_marker, "_marker_lock", unavailable):
        run_marker.write_identity_record(5476)
    assert not run_marker.pid_path(5476).exists()


def test_a_failed_record_write_does_not_stop_the_publication(home: Path) -> None:
    # Best-effort, as write_marker is: the credential is still published, and a
    # command run then is refused with the restart hint, as on a failed marker write.
    with mock.patch.object(run_marker, "atomic_write", side_effect=OSError("disk full")):
        _publish(home)
    assert not run_marker.pid_path(5476).exists()
    assert run_marker.read_secret(5476) == "mine"
