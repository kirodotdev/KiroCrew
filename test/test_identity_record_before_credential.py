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
        seen.append((Path(path).name, run_marker.pid_path(5476).exists()))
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


def test_a_successor_record_is_not_overwritten(home: Path) -> None:
    with mock.patch.object(run_marker, "_record_names_another_live_gateway", return_value=True):
        assert run_marker.write_identity_record(5476) is False
        _publish(home)
    assert not run_marker.pid_path(5476).exists()
    # A decline does not stop the boot, as write_marker's own decline does not:
    # the other gateway's record is not this process's to replace.
    assert run_marker.read_secret(5476) == "mine"


def test_no_lock_means_no_record(home: Path) -> None:
    @contextlib.contextmanager
    def unavailable(port: int, path: Path | None = None) -> Iterator[bool]:
        yield False

    with mock.patch.object(run_marker, "_marker_lock", unavailable):
        assert run_marker.write_identity_record(5476) is False
    assert not run_marker.pid_path(5476).exists()


def test_a_failed_write_fails_the_publication_before_any_credential(home: Path) -> None:
    # The caller answers OSError by tearing the runner down, so the gateway never
    # reports ready with a credential its clients would refuse to send.
    with mock.patch.object(run_marker, "atomic_write", side_effect=ValueError("disk full")):
        with pytest.raises(OSError):
            run_marker.write_identity_record(5476)
        with pytest.raises(OSError):
            _publish(home)
    assert run_marker.read_secret(5476) == ""
    assert not (home / ".local_secret").exists()


def test_success_returns_true(home: Path) -> None:
    assert run_marker.write_identity_record(5476) is True
    assert run_marker.read_pid(5476) == os.getpid()
