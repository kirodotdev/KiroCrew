"""A SEL chain-lock hold whose unlock raises still leaves the registry.

The hold's fd is closed whether or not the unlock succeeds. A record left in
``_CHAIN_HOLDS`` after that would be joined by the next audit write, whose
release closes the same fd number again: by then the number can belong to
another owner, such as an event loop's self-pipe.
"""

from __future__ import annotations

import contextlib
import os

from sel_helpers import _make_event, reset_singleton  # noqa: F401 -- autouse fixture

from kiro_crew import platform_compat
from kiro_crew import sel as kiro_crew_sel
from kiro_crew.sel import SecurityEventLog


def test_a_failed_unlock_does_not_leave_a_closed_fd_registered(tmp_path, monkeypatch):
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    key = str(log._chain_lock_path())
    real_release = platform_compat.release_lock

    def _failing_release(fd: int) -> None:
        real_release(fd)
        raise OSError("unlock failed")

    monkeypatch.setattr(platform_compat, "release_lock", _failing_release)
    with contextlib.suppress(OSError):
        log.log(_make_event(event_id="first"))
    monkeypatch.setattr(platform_compat, "release_lock", real_release)

    assert key not in kiro_crew_sel._CHAIN_HOLDS, "a hold with a closed fd stayed registered"

    reader, writer = os.pipe()
    try:
        log.log(_make_event(event_id="second"))
        os.fstat(reader)
        os.fstat(writer)
    finally:
        os.close(reader)
        os.close(writer)
    assert "second" in log._path.read_text(encoding="utf-8")
