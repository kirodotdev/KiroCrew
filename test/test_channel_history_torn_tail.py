"""Channel history after a torn last line or a failed append.

The store appends one JSON record per line, and its reader skips a line it
cannot parse. A kill between a partial write and its newline leaves a torn last
line; a full disk keeps the bytes a failed write accepted. Either way the next
record must start on a fresh line, and a failed append must leave the file as it
was, or the reader drops the old row and the new one together.

The failed-write test runs the append in a child process whose file-size limit
(``RLIMIT_FSIZE``) ends partway through the new line, so the kernel takes the
first part and the next write fails, the short write a full disk makes. The
parent then appends with no limit, as when space comes back, and reads the file
back with the store's own reader. All state is under ``tmp_path``, and the child
gets ``KIROCREW_HOME`` pointed there too.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew.channel_history import ChannelHistory, HistoryEntry
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_CHILD = textwrap.dedent("""
    import json, resource, signal, sys
    from pathlib import Path
    sys.path.insert(0, sys.argv[1])
    from test_channel_history_torn_tail import append_one
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    home, limit = Path(sys.argv[2]), int(sys.argv[3])
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, resource.getrlimit(resource.RLIMIT_FSIZE)[1]))
    try:
        append_one(home, "PARTIAL", "x" * 400)
    except OSError as exc:
        print(json.dumps({"errno": exc.errno}))
    else:
        print(json.dumps({"errno": None}))
    """)

# Linux only: macOS checks RLIMIT_FSIZE against the descriptor offset, not the
# append position, so the limit there does not make the short write a full disk makes.
linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="RLIMIT_FSIZE models a full disk on Linux"
)

# A 0200 file refuses a read open only for a non-root owner on POSIX.
posix_non_root = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX modes and a non-root owner"
)


def store_path(home: Path) -> Path:
    """The channel's history file under the data home *home*."""
    return home / "history" / "C1.jsonl"


def append_one(home: Path, tag: str, pad: str = "") -> None:
    """Append one record tagged *tag* through the store's own appender."""
    history = ChannelHistory(history_dir=home / "history")
    history._append_to_disk("C1", HistoryEntry("u", tag + pad, wall_ts=time.time()))


def read_back(home: Path) -> list[str]:
    """The tags the store's reader returns, in file order."""
    history = ChannelHistory(history_dir=home / "history")
    history.set_observe("C1")
    return [e.text for e in history._channels.get("C1", [])]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize(
    "tail",
    [b'{"user": "u", "text": "to', b"\x00" * 40, b'{"user": "u"}\r'],
    ids=["torn", "nul", "bare-cr"],
)
def test_the_next_record_after_a_torn_tail_reads_back_whole(home, tail):
    append_one(home, "first")
    with open(store_path(home), "ab") as handle:
        handle.write(tail)  # a kill mid-append: no handler ran
    append_one(home, "NEW")
    rows = read_back(home)
    assert rows[0] == "first" and rows[-1] == "NEW", rows


def test_an_append_writes_what_a_text_mode_append_writes(home):
    """Control: on a healthy file, missing at first, the bytes are the old ones."""
    append_one(home, "first")
    append_one(home, "caf\u00e9 \u2713")
    raw = store_path(home).read_bytes()
    lines = raw.decode("utf-8").split(os.linesep)
    assert lines[-1] == "" and len(lines) == 3, raw
    with open(home / "expected.jsonl", "w", encoding="utf-8") as handle:
        for line in lines[:-1]:
            handle.write(line + "\n")
    assert (home / "expected.jsonl").read_bytes() == raw
    assert read_back(home) == ["first", "caf\u00e9 \u2713"]


def test_a_record_after_a_crlf_ended_line_starts_no_blank_line(home):
    append_one(home, "first")
    path = store_path(home)
    path.write_bytes(path.read_bytes().rstrip(b"\r\n") + b"\r\n")
    append_one(home, "NEW")
    assert path.read_bytes().count(b"\n") == 2, "a CRLF end needs no extra line break"
    assert read_back(home) == ["first", "NEW"]


@linux_only
def test_a_failed_append_leaves_the_file_as_it_was(home):
    append_one(home, "first")
    before = store_path(home).read_bytes()
    # The child imports the same kiro_crew this test does, not whatever the venv installed.
    src = str(Path(kiro_crew.__file__).resolve().parents[1])
    env = {**os.environ, "KIROCREW_HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [src, os.environ.get("PYTHONPATH")]))
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            _CHILD,
            str(Path(__file__).parent),
            str(home),
            str(len(before) + 40),
        ],
        cwd=str(home),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,  # under the test's own timeout, so a stalled child is named
    )
    assert done.returncode == 0, done.stderr[-2000:]
    raised = json.loads(done.stdout.strip().splitlines()[-1])
    assert raised == {"errno": None}, "the store logs a failed append and goes on"
    assert store_path(home).read_bytes() == before, "partial row left"
    append_one(home, "NEW")
    assert read_back(home) == ["first", "NEW"]


def test_the_reader_skips_a_blank_line(home):
    """Control: the write-only fallback can leave a blank line before its row."""
    append_one(home, "first")
    with open(store_path(home), "ab") as handle:
        handle.write(b"\n")
    append_one(home, "NEW")
    assert read_back(home) == ["first", "NEW"]


@posix_non_root
@pytest.mark.parametrize("tail", [b"", b'{"user": "u", "text": "to'], ids=["whole", "torn"])
def test_a_write_only_file_keeps_the_row(home, tail):
    append_one(home, "first")
    path = store_path(home)
    with open(path, "ab") as handle:
        handle.write(tail)
    path.chmod(0o200)  # someone made it write-only: the read-write open is refused
    try:
        append_one(home, "NEW")
    finally:
        path.chmod(0o600)
    assert read_back(home) == ["first", "NEW"]
