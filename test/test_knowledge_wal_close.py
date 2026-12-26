"""Another process's close of the knowledge library must keep the -wal the gateway writes through.

POSIX drops every record lock a process holds on a file when it closes ANY
descriptor of that file. A gateway that lost its locks on ``knowledge.db`` that
way keeps writing through its open ``-wal``. When another process then closes
its last connection to the library -- the agent tool server after a search or a
dedup, each on a thread of its own -- SQLite sees no lock, checkpoints and
deletes ``-wal`` and ``-shm``, and the gateway's later commits go to an unlinked
file no other process reads. Every test uses a real SQLite file under ``tmp_path``.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import sqlite3 as stdlib_sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.xdist_group(name="knowledge_wal_close")

# One case file path per stdin line. Each case runs in a fork of this one interpreter,
# which runs one knowledge tool of the agent tool server on a thread of its own, as that
# server does for every call, collects what the thread left behind and exits.
# "without-setconfig" is what a driver with no Connection.setconfig (pysqlite3) reports.
_OTHER_PROCESS = """
import gc
import json
import os
import sys
import threading
import traceback
from pathlib import Path

from kiro_crew import mcp_core, sqlite_wal
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.mcp_tools import knowledge


class _Audit:
    def log_tool_invocation(self, **_fields):
        pass


def run(case):
    os.environ.clear()
    os.environ.update(case["env"])
    os.chdir(case["cwd"])
    if case["driver"] == "without-setconfig":
        sqlite_wal.keep_wal_on_close = lambda conn: False
    mcp_core.sel = _Audit
    # The search tool's cached store, without its embedding model.
    mcp_core._get_knowledge_search = lambda db_path, cfg_path: (KnowledgeStore(case["db"]), None)
    failed = []

    def call():
        try:
            if case["tool"] == "search":
                knowledge.local_knowledge_search("local_knowledge_search", {"query": "note"})
            else:
                knowledge.knowledge_dedup("knowledge_dedup", {})
        except BaseException as exc:
            failed.append(exc)
            raise

    thread = threading.Thread(target=call)
    thread.start()
    thread.join()
    gc.collect()
    return 1 if failed else 0


for line in sys.stdin:
    case = json.loads(Path(line.strip()).read_text(encoding="utf-8"))
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            os.dup2(2, 1)  # stdout carries the verdicts; the case's own output goes to stderr
            code = run(case)
        except BaseException:
            traceback.print_exc()
        sys.stderr.flush()
        sys.exit(code)
    _, status = os.waitpid(pid, 0)
    reply = {"id": case["id"], "returncode": os.waitstatus_to_exitcode(status)}
    print(json.dumps(reply), flush=True)
"""


class _OtherProcess:
    """The module's one other-process interpreter (_OTHER_PROCESS): a fork per case."""

    def __init__(self, workdir: Path) -> None:
        self._workdir = workdir
        self._log = workdir / "stderr.log"
        self._errors = self._log.open("wb")
        self._proc: subprocess.Popen[str] | None = subprocess.Popen(
            [sys.executable, "-c", _OTHER_PROCESS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._errors,
            text=True,
            encoding="utf-8",
            cwd=workdir,
            env=os.environ.copy(),
            start_new_session=True,
        )
        self._next_id = 0
        self._replies: queue.Queue[str] = queue.Queue()
        replies, stdout = self._replies, self._proc.stdout
        assert stdout is not None

        def pump() -> None:
            for line in stdout:
                replies.put(line)
            replies.put("")  # end of file: the process is gone

        self._pump = threading.Thread(target=pump, daemon=True)
        self._pump.start()

    def run_tool(self, db: Path, *, home: Path, cwd: Path, tool: str, driver: str) -> None:
        """Run *tool* on *db* in another process and exit; fail on its error."""
        proc = self._proc
        assert proc is not None and proc.stdin is not None, "an earlier case stopped the child"
        self._next_id += 1
        case = {
            "id": self._next_id,
            "db": str(db),
            "cwd": str(cwd),
            "env": dict(os.environ, KIROCREW_HOME=str(home)),
            "tool": tool,
            "driver": driver,
        }
        # A file, so the stdin write stays a few bytes and never fills the pipe.
        case_file = self._workdir / f"case-{self._next_id}.json"
        case_file.write_text(json.dumps(case), encoding="utf-8")
        try:
            proc.stdin.write(f"{case_file}\n")
            proc.stdin.flush()
            line = self._replies.get(timeout=default_timeout())
        except (OSError, queue.Empty) as exc:
            self.close(kill=True)
            raise AssertionError(f"no verdict for {db} ({exc!r}); stderr: {self._tail()}") from None
        try:
            reply = json.loads(line) if line else None
        except ValueError:
            reply = None
        if not isinstance(reply, dict) or reply.get("id") != case["id"]:
            self.close(kill=True)
            raise AssertionError(f"no verdict for {db} (got {line!r}); stderr: {self._tail()}")
        assert reply["returncode"] == 0, f"the case for {db} failed; stderr: {self._tail()}"

    def _tail(self) -> str:
        return self._log.read_text(encoding="utf-8", errors="replace")[-2000:]

    def close(self, kill: bool = False) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        budget = default_timeout() / 3  # three waits share one lost-run ceiling
        try:
            if not kill and proc.stdin is not None:
                with contextlib.suppress(OSError):
                    proc.stdin.close()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=budget)
        finally:
            # The whole session, so a fork still running a case goes too.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=budget)
            self._pump.join(timeout=budget)
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    with contextlib.suppress(OSError):
                        stream.close()
            self._errors.close()
        assert not self._pump.is_alive(), "the child's stdout stayed open"


@pytest.fixture(scope="module")
def other_process(tmp_path_factory):
    child = _OtherProcess(tmp_path_factory.mktemp("other-process"))
    yield child
    child.close()


def _drop_this_process_locks(db: Path) -> None:
    """What a plain open + read + close of the live files does to their locks.

    Losing the lock on ``knowledge.db`` alone is not enough: the ``-shm`` lock still
    stops the other process's close from deleting the ``-wal``.
    """
    for name in (str(db), f"{db}-shm"):
        with open(name, "rb") as handle:
            handle.read(16)


@pytest.mark.skipif(os.name == "nt", reason="POSIX record-lock semantics")
@pytest.mark.parametrize("driver", ["store-driver", "without-setconfig"])
@pytest.mark.parametrize("tool", ["search", "dedup"])
def test_another_process_close_keeps_the_wal_a_lockless_gateway_writes_through(
    tmp_path: Path, opened, other_process, tool: str, driver: str
):
    home = tmp_path / "home"
    db = home / "workspace" / "knowledge" / "knowledge.db"
    db.parent.mkdir(parents=True)
    gateway = opened(KnowledgeStore(str(db)))
    gateway.add_item("before", "a note written before", "document")
    wal = Path(f"{db}-wal")
    wal_inode = wal.stat().st_ino
    _drop_this_process_locks(db)

    other_process.run_tool(db, home=home, cwd=tmp_path, tool=tool, driver=driver)

    assert wal.exists(), "the other process deleted the -wal the gateway writes through"
    assert wal.stat().st_ino == wal_inode
    gateway.add_item("after", "a note written after", "document")
    reader = stdlib_sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        titles = {row[0] for row in reader.execute("SELECT title FROM items")}
        assert reader.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        reader.close()
    assert {"before", "after"} <= titles
