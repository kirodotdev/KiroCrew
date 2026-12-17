"""A SEL append that runs out of disk leaves the log as it was.

A write that runs out of room keeps the bytes the kernel accepted. Left in
``security_events.jsonl``, that fragment is an unparseable line, and every later
``verify_integrity`` counts it as not valid, so ``security verify`` reports
COMPROMISED for a cause that is not tampering. The append runs in a child process
whose file-size limit (``RLIMIT_FSIZE``) ends partway through the new record, as
in ``test_atomic_write_append_line.py``: the kernel takes the first bytes and the
next write fails with EFBIG, the same short write a full disk makes. The parent
then logs with no limit, as when space comes back. All state is under
``tmp_path``, and the child gets ``KIROCREW_HOME`` pointed there too.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from sel_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _make_event,
    reset_singleton,
)

from kiro_crew.sel import SecurityEvent, SecurityEventLog
from kiro_crew.testing.wait import default_timeout

_CHILD = textwrap.dedent("""
    import json, resource, signal, sys
    from pathlib import Path
    from kiro_crew.sel import SecurityEvent, SecurityEventLog
    base, limit = Path(sys.argv[1]), int(sys.argv[2])
    log = SecurityEventLog(base_dir=base, sync=True)
    event = SecurityEvent(
        event_id="disk-full",
        timestamp="2026-05-13T00:00:00+00:00",
        event_type="tool_invocation",
        caller_identity="dashboard:abc",
        agent="kirocrew",
        source="dashboard",
        operation="execute_bash",
    )
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    if sys.platform == "darwin":
        # macOS checks RLIMIT_FSIZE against the descriptor's offset, which is 0 for a fresh
        # O_APPEND descriptor, and refuses the take-back truncate too (length > limit). So the
        # limit cannot end the write partway through: take the kernel out and fail the same way.
        import errno, os
        import kiro_crew.sel_append as sel_append

        def short_then_full(fd, data, path):
            os.write(fd, data[:40])
            raise OSError(errno.EFBIG, "File too large")

        sel_append._write_all = short_then_full
    else:
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
    try:
        log.log(event, critical=True)
    except OSError as exc:
        print(json.dumps({"errno": exc.errno}))
    else:
        print(json.dumps({"errno": None}))
    """)

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="RLIMIT_FSIZE is POSIX")


def _log_with_space_running_out(tmp_path: Path, limit: int) -> dict:
    """Log one critical event in a child whose file-size limit is *limit* bytes."""
    env = {**os.environ, "KIROCREW_HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run(
        [sys.executable, "-c", _CHILD, str(tmp_path), str(limit)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


@posix_only
def test_a_failed_append_leaves_no_partial_record(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    for n in range(3):
        log.log(_make_event(event_id=f"before-{n}"))
    live = tmp_path / "security_events.jsonl"
    before = live.read_bytes()

    child = _log_with_space_running_out(tmp_path, len(before) + 40)

    assert child["errno"] == errno.EFBIG, f"the critical caller must still see the failure: {child}"
    assert live.read_bytes() == before, "a failed append must leave the log at its size before"
    SecurityEventLog._instance = None
    SecurityEventLog._initialized = False
    log = SecurityEventLog(base_dir=tmp_path, sync=True)  # space is back
    for n in range(2):
        log.log(_make_event(event_id=f"after-{n}"))
    assert log.verify_integrity() == (5, 5)


def test_a_failed_write_takes_back_only_its_own_bytes(tmp_path: Path, monkeypatch) -> None:
    """Cross-platform: a crash fragment that predates the append is kept."""
    import kiro_crew.sel_append as sel_append

    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    log.log(_make_event(event_id="e0"))
    live = tmp_path / "security_events.jsonl"
    fragment = b'{"event_id": "torn", "prev_ha'
    with open(live, "ab") as f:
        f.write(fragment)
    before = live.read_bytes()

    def short_then_full(fd: int, data: bytes, path: Path) -> None:
        os.write(fd, data[:25])
        raise OSError(errno.ENOSPC, "No space left on device")

    event: SecurityEvent = _make_event(event_id="lost")
    with monkeypatch.context() as mp:
        mp.setattr(sel_append, "_write_all", short_then_full)
        with pytest.raises(OSError):
            log.log(event, critical=True)
    assert live.read_bytes() == before
    log.log(_make_event(event_id="e1"))
    total, valid = log.verify_integrity()
    assert (total, valid) == (3, 2)  # e0 and e1 chain; only the old fragment is not valid
