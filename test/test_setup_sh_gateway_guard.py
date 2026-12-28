"""The "gateway already running" guard in docs/guides/assets/setup.sh fires.

`pgrep -f` reads its pattern as an extended regular expression, where `\\|` is
a literal bar, so a guard spelled with `\\|` matches no process and setup.sh
would install its user service over a running gateway. These tests start a
stand-in whose command line holds `kirocrew gateway`, then run the guard's own
line from the script against it.
"""

from __future__ import annotations

import contextlib
import re
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew.platform_compat import terminate_and_reap_sync
from kiro_crew.testing.wait import default_timeout, wait_until

ROOT = Path(__file__).resolve().parents[1]
SETUP_SH = ROOT / "docs" / "guides" / "assets" / "setup.sh"

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux")
    or shutil.which("pgrep") is None
    or shutil.which("bash") is None,
    reason="the stand-in's command line is read from /proc and the guard needs pgrep and bash",
)


def _guard_line() -> str:
    lines = [
        ln
        for ln in SETUP_SH.read_text(encoding="utf-8").splitlines()
        if ln.startswith("if pgrep -f ")
    ]
    assert len(lines) == 1, lines
    return lines[0]


def _guard_pattern() -> str:
    match = re.match(r'if pgrep -f "([^"]+)"', _guard_line())
    assert match, _guard_line()
    return match.group(1)


#: One stand-in command line per alternative of the guard's pattern.
PHRASES = ("kirocrew gateway", "-m kiro_crew gateway")


@contextlib.contextmanager
def _stand_in_gateway(phrase: str) -> Iterator[int]:
    tag = f"guard-test-{uuid.uuid4().hex}"
    # The phrase rides as a trailing argument: an `exec -a` argv[0] is lost when
    # `sleep` is a shebang script (coreutils-single), but argv tails are kept.
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)", f"{phrase} {tag}"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    cmdline = Path(f"/proc/{proc.pid}/cmdline")
    try:
        wait_until(
            lambda: tag.encode() in cmdline.read_bytes(),
            ignoring=(OSError,),
            describe=lambda: cmdline.read_bytes() if cmdline.exists() else "gone",
        )
        yield proc.pid
    finally:
        terminate_and_reap_sync(proc, grace=default_timeout())


@pytest.mark.parametrize("phrase", PHRASES)
def test_guard_pattern_finds_a_running_gateway(phrase: str) -> None:
    with _stand_in_gateway(phrase) as pid:
        result = subprocess.run(
            ["pgrep", "-f", _guard_pattern()],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    assert str(pid) in result.stdout.split(), result


@pytest.mark.parametrize("phrase", PHRASES)
def test_guard_block_stops_the_script(phrase: str, tmp_path: Path) -> None:
    # Run from a file: a `bash -c` command line would itself hold the phrase.
    script = tmp_path / "guard.sh"
    script.write_text(
        f"{_guard_line()}\n    echo FIRED\n    exit 0\nfi\necho SILENT\n", encoding="utf-8"
    )
    with _stand_in_gateway(phrase):
        result = subprocess.run(
            ["bash", str(script)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    assert result.stdout.strip() == "FIRED", result
