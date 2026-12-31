"""The dumps an in-place restart's earlier images leave are swept by the next boot.

``os.execv`` keeps the pid and start identity; each earlier image marked its dump clean
before the exec closed its fd. Read as live, they filled ``max_dumps`` and pushed out a stall's.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from test_crash_dump_store import (
    _create_stacked_dump,
    _mark_clean_exit,
    _write_dump_with_start,
    opened_dump_file,
)

from kiro_crew.dashboard import crash_dump_store as cds
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import default_timeout

_STALL = f"{cds.DUMP_PREFIX}20261215T100000Z{cds.DUMP_SUFFIX}"


def _alive(pid: int) -> bool:
    return pid == os.getpid()


def _own_dump(dumps_dir: Path, stamp: str) -> Path:
    """A header-only dump naming this process, as an earlier image of it wrote one."""
    return _write_dump_with_start(dumps_dir, stamp, os.getpid(), cds._pid_start_id(os.getpid()))


def _stall_dump(dumps_dir: Path) -> Path:
    """A real stall's dump (its owner long gone), and the oldest file there."""
    stall = _create_stacked_dump(dumps_dir, _STALL)
    os.utime(stall, (time.time() - 3600,) * 2)
    return stall


def _left(dumps_dir: Path) -> list[str]:
    return sorted(p.name for p in dumps_dir.glob(f"{cds.DUMP_PREFIX}*{cds.DUMP_SUFFIX}"))


@pytest.mark.parametrize("restarts", [1, 9, 12])
def test_the_boot_after_in_place_restarts_keeps_the_stall_dump(
    tmp_path: Path, restarts: int
) -> None:
    stall = _stall_dump(tmp_path)
    leftovers = [
        _mark_clean_exit(_own_dump(tmp_path, f"20261215T1{i:02d}000Z"))
        for i in range(1, restarts + 1)
    ]
    assert cds._owner_alive(leftovers[0], _alive) is False

    # The next image's boot, in heartbeat.py's order.
    swept = cds.sweep_stale_dumps(tmp_path, is_pid_alive=_alive)
    rotated = cds.rotate_dumps(dumps_dir=tmp_path, is_pid_alive=_alive)

    assert _left(tmp_path) == [stall.name], f"swept={swept}, rotated={rotated}"
    assert (swept, rotated) == (restarts, 0)
    assert list(tmp_path.glob(f"*{cds.CLEAN_EXIT_SUFFIX}")) == []


def test_rotation_on_its_own_takes_the_earlier_images_dumps_before_the_stall_dump(
    tmp_path: Path,
) -> None:
    # The boot's sweep removes them first; rotation must read them as a stopped owner's too.
    stall = _stall_dump(tmp_path)
    for i in range(1, 5):
        _mark_clean_exit(_own_dump(tmp_path, f"20261215T1{i:02d}000Z"))

    rotated = cds.rotate_dumps(max_dumps=3, dumps_dir=tmp_path, is_pid_alive=_alive)

    assert stall.exists(), f"rotated={rotated}, left={_left(tmp_path)}"
    assert rotated > 0 and len(_left(tmp_path)) == 5 - rotated


def test_the_dump_this_image_opened_stays_protected_while_its_exit_marks_it(
    tmp_path: Path,
) -> None:
    with opened_dump_file(tmp_path) as mine:
        # What this image's exit or in-place restart leaves just before it ends,
        # and what a failed exec leaves until it is withdrawn.
        cds.record_clean_exit()
        assert mine.path.with_name(mine.path.name + cds.CLEAN_EXIT_SUFFIX).exists()

        assert cds._owner_alive(mine.path, lambda pid: False) is True
        assert cds.sweep_stale_dumps(tmp_path, is_pid_alive=lambda pid: False) == 0
        assert (
            cds.rotate_dumps(max_dumps=1, dumps_dir=tmp_path, is_pid_alive=lambda pid: False) == 0
        )
        assert mine.path.exists()


# One gateway image: the boot's two steps and its own dump, its pid and start id on
# the log, then, unless it is the last, the clean mark and an exec into the next. A
# clock fixed per image names each dump as restarts a minute apart would.
_IMAGE = textwrap.dedent("""
    import os, sys
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    from kiro_crew.dashboard import crash_dump_store as cds

    script, dumps, image, last, log = sys.argv
    image, last, own = int(image), int(last), os.getpid()

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc) + timedelta(minutes=image)

    cds.datetime = _Clock
    alive = lambda pid: pid == own
    cds.sweep_stale_dumps(Path(dumps), is_pid_alive=alive)
    cds.rotate_dumps(dumps_dir=Path(dumps), is_pid_alive=alive)
    cds.open_dump_file(Path(dumps))
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"{own} {cds._pid_start_id(own)}\\n")
    if image < last:
        cds.record_clean_exit()
        os.execv(sys.executable, [sys.executable, script, dumps, str(image + 1), str(last), log])
    """)


@pytest.mark.skipif(sys.platform == "win32", reason="only POSIX keeps the pid across an exec")
def test_real_in_place_execs_leave_only_the_running_images_dump(tmp_path: Path) -> None:
    dumps, home = tmp_path / "crash-dumps", tmp_path / "home"
    dumps.mkdir()
    home.mkdir()
    stall = _stall_dump(dumps)
    script, log = tmp_path / "image.py", tmp_path / "images.log"
    script.write_text(_IMAGE, encoding="utf-8")
    images = 10  # nine execs: read as live, their dumps would fill the cap and push the stall's out

    run = subprocess.run(
        [sys.executable, str(script), str(dumps), "0", str(images - 1), str(log)],
        env={**os.environ, "HOME": str(home), "KIROCREW_HOME": str(home / ".kiro" / "crew")},
        cwd=tmp_path,
        capture_output=True,
        timeout=default_timeout(),
        **UTF8_TEXT,
    )
    assert run.returncode == 0, run.stderr

    # One pid and one start identity across every exec: otherwise the earlier
    # dumps would read as a dead process's and this would pass for the wrong reason.
    identities = log.read_text(encoding="utf-8").splitlines()
    assert len(identities) == images and len(set(identities)) == 1, identities
    assert _left(dumps) == sorted(
        [stall.name, f"{cds.DUMP_PREFIX}20261215T110900Z{cds.DUMP_SUFFIX}"]
    )
