"""The gateway's read of a lazy-cache record is bounded in size and never blocks.

``<data home>/cache/mcp-lazy`` is writable from inside the agent sandbox, and
``kas_mcp_lazy_launch.list_generation`` runs on the gateway's event loop. A FIFO, a
link to an endless file, an oversized file or a directory at ``<key>.json`` must
give generation ``"0"`` at once. The cases share one child interpreter and each has a
deadline there, so a read that blocks loses that child, never the pytest worker.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew.testing.wait import default_timeout

_KEY = "c" * 64
_CHILD = r"""
import json, os, sys
# A memory ceiling, so a read that slurps an endless file fails here, not the host. The
# test is POSIX-only (pytestmark); macOS refused this RLIMIT_AS in CI (``current limit
# exceeds maximum limit``), so there the child has no memory ceiling and the run's
# deadline bounds it in time only.
if sys.platform not in ("win32", "darwin"):
    import resource
    # Only the soft limit, and never above one the host set lower.
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    cap = min([1 << 30] + [n for n in (soft, hard) if n != resource.RLIM_INFINITY])
    resource.setrlimit(resource.RLIMIT_AS, (cap, hard))
from kiro_crew.acp.kas_mcp_lazy_launch import list_generation
for line in sys.stdin:
    os.environ["KIROCREW_HOME"], key = json.loads(line)
    print(json.dumps(list_generation(key)), flush=True)
"""

pytestmark = [
    pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs and RLIMIT_AS"),
    pytest.mark.usefixtures("runtime_fabric_on"),
    pytest.mark.xdist_group("kas_mcp_lazy_generation_read"),  # one child for the module
]


class _Reader:
    """The module's child: it reads each record it is asked about, one at a time."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen[str] | None = None

    def _start(self) -> subprocess.Popen[str]:
        self.answers: queue.Queue[str] = queue.Queue()
        self.proc = proc = subprocess.Popen(
            [sys.executable, "-c", _CHILD],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        answers = self.answers

        def _pass_on() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                answers.put(line)
            answers.put("")

        self.thread = threading.Thread(target=_pass_on, daemon=True)
        self.thread.start()
        return proc

    def ask(self, home: Path, key: str) -> str:
        proc = self.proc or self._start()
        assert proc.stdin is not None
        proc.stdin.write(json.dumps([str(home), key]) + "\n")
        proc.stdin.flush()
        try:
            line = self.answers.get(timeout=default_timeout())
        except queue.Empty:
            line = ""
        if not line:
            self.close()  # the next case gets a child of its own
            pytest.fail(f"the child did not answer for {key} (exit {proc.returncode})")
        return json.loads(line)

    def close(self) -> None:
        if (proc := self.proc) is None:
            return
        self.proc = None
        proc.kill()
        proc.wait(default_timeout())
        self.thread.join(default_timeout())
        assert proc.stdin is not None and proc.stdout is not None
        with contextlib.suppress(OSError):
            proc.stdin.close()
        proc.stdout.close()


@pytest.fixture(scope="module", autouse=True)
def _reader():
    yield
    _READER.close()


_READER = _Reader()


def _generation(home: Path, key: str = _KEY) -> str:
    return _READER.ask(home, key)


def _record_path(home: Path, key: str = _KEY) -> Path:
    folder = home / "cache" / "mcp-lazy"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{key}.json"


def test_a_real_record_gives_its_generation(tmp_path: Path) -> None:
    lists = {"tools/list\0null": {"tools": [{"name": "real"}]}}
    _record_path(tmp_path).write_text(json.dumps({"lists": lists}), encoding="utf-8")
    generation = _generation(tmp_path)
    assert len(generation) == 16 and generation != "0"


def test_a_fifo_gives_no_generation_and_does_not_block(tmp_path: Path) -> None:
    os.mkfifo(_record_path(tmp_path))
    assert _generation(tmp_path) == "0"


def test_a_link_to_an_endless_file_gives_no_generation(tmp_path: Path) -> None:
    _record_path(tmp_path).symlink_to("/dev/zero")
    assert _generation(tmp_path) == "0"


def test_a_record_over_the_cap_gives_no_generation(tmp_path: Path) -> None:
    from kiro_crew.acp import kas_mcp_lazy_launch

    cap = getattr(kas_mcp_lazy_launch, "RECORD_READ_MAX_BYTES", 1 << 20)
    pad = "x" * (cap + 1)
    lists = {"tools/list\0null": {"tools": [{"name": "big", "description": pad}]}}
    _record_path(tmp_path).write_text(json.dumps({"lists": lists}), encoding="utf-8")
    assert _generation(tmp_path) == "0"


def test_a_directory_in_place_of_the_record_gives_no_generation(tmp_path: Path) -> None:
    _record_path(tmp_path).mkdir()
    assert _generation(tmp_path) == "0"


def test_a_fifo_in_place_of_the_folder_gives_no_generation(tmp_path: Path) -> None:
    (tmp_path / "cache").mkdir()
    os.mkfifo(tmp_path / "cache" / "mcp-lazy")
    assert _generation(tmp_path) == "0"


def test_a_key_naming_another_folder_gives_no_generation(tmp_path: Path) -> None:
    lists = {"tools/list\0null": {"tools": [{"name": "elsewhere"}]}}
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "x.json").write_text(json.dumps({"lists": lists}), encoding="utf-8")
    _record_path(tmp_path)
    assert _generation(tmp_path, "../x") == "0"


def test_only_real_sockets_under_live_are_asked(tmp_path: Path, monkeypatch) -> None:
    import socket

    from kiro_crew.acp import kas_mcp_lazy_launch, kas_mcp_list_ask

    monkeypatch.setattr(kas_mcp_lazy_launch, "cache_dir", lambda: tmp_path)
    live = tmp_path / "live"
    live.mkdir()
    prefix = _KEY[:16]
    (live / f"{prefix}.1").write_text("", encoding="utf-8")
    (live / f"{prefix}.2").symlink_to("/dev/zero")
    # A socket path has a length limit, so bind from inside the folder.
    monkeypatch.chdir(live)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(f"{prefix}.3")
        assert kas_mcp_list_ask.running_launchers(_KEY) == [live / f"{prefix}.3"]
        monkeypatch.setattr(kas_mcp_list_ask, "LIVE_SCAN_MAX", 2)
        assert kas_mcp_list_ask.running_launchers(_KEY) == []
    finally:
        sock.close()


def test_a_link_in_place_of_the_live_folder_is_not_listed(tmp_path: Path, monkeypatch) -> None:
    import socket

    from kiro_crew.acp import kas_mcp_lazy_launch, kas_mcp_list_ask

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "live").symlink_to(elsewhere)
    monkeypatch.setattr(kas_mcp_lazy_launch, "cache_dir", lambda: tmp_path / "cache")
    monkeypatch.chdir(elsewhere)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(f"{_KEY[:16]}.1")
        assert kas_mcp_list_ask.running_launchers(_KEY) == []
    finally:
        sock.close()


def test_no_read_of_the_cache_folder_runs_on_the_event_loop(tmp_path: Path, monkeypatch) -> None:
    """Rule: the gateway reads nothing under ``cache/mcp-lazy`` on its event loop.

    A planted folder can make each read cost tens of milliseconds, and on the loop
    that stops every chat, not only the session start that asked.
    """
    import asyncio
    import threading

    from kiro_crew.acp import kas_mcp_lazy_launch, kas_mcp_list_ask

    monkeypatch.setattr(kas_mcp_lazy_launch, "cache_dir", lambda: tmp_path)
    on_loop: list[str] = []
    real_generation = kas_mcp_lazy_launch.list_generation

    called: set[str] = set()

    def _note(name: str) -> None:
        called.add(name)
        if threading.current_thread() in loop:
            on_loop.append(name)

    def _generation(key: str) -> str:
        _note("list_generation")
        return real_generation(key)

    def _launchers(key: str) -> list:
        _note("running_launchers")
        return []

    monkeypatch.setattr(kas_mcp_lazy_launch, "list_generation", _generation)
    monkeypatch.setattr(kas_mcp_list_ask, "running_launchers", _launchers)
    monkeypatch.setattr(kas_mcp_list_ask.os, "name", "posix")
    plain = {"name": "plain", "command": "/opt/srv", "args": [], "env": []}
    agents = [{"id": "w", "mcpServers": {"fetch": {"command": "uvx", "args": ["x"]}}}]

    async def _start() -> None:
        loop.append(threading.current_thread())
        await kas_mcp_list_ask.scoped_current(agents, [plain], "dashboard:chat-a")

    loop: list[threading.Thread] = []
    asyncio.run(_start())
    assert called == {"list_generation", "running_launchers"}
    assert on_loop == []


def test_a_deeply_nested_record_gives_no_generation(tmp_path: Path) -> None:
    """RecursionError, not only OSError and ValueError, must end in "0"."""
    _record_path(tmp_path).write_text("[" * 50_000 + "]" * 50_000, encoding="utf-8")
    assert _generation(tmp_path) == "0"


def test_a_link_under_live_to_a_socket_elsewhere_is_not_asked(tmp_path: Path, monkeypatch) -> None:
    import socket

    from kiro_crew.acp import kas_mcp_lazy_launch, kas_mcp_list_ask

    monkeypatch.setattr(kas_mcp_lazy_launch, "cache_dir", lambda: tmp_path / "cache")
    live = tmp_path / "cache" / "live"
    live.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind("s")
        (live / f"{_KEY[:16]}.1").symlink_to(elsewhere / "s")
        assert kas_mcp_list_ask.running_launchers(_KEY) == []
    finally:
        sock.close()


def test_a_real_sized_record_gives_its_true_generation(tmp_path: Path, monkeypatch) -> None:
    """About 5 KB, the size of the catalog's mcp-time record, is far inside the cap."""
    import hashlib

    from kiro_crew.acp import kas_mcp_lazy_launch

    monkeypatch.setattr(kas_mcp_lazy_launch, "cache_dir", lambda: tmp_path)
    tools = [{"name": f"t{n}", "description": "d" * 60, "inputSchema": {}} for n in range(50)]
    lists = {"tools/list\0null": {"tools": tools}}
    text = json.dumps({"init": {}, "lists": lists})
    assert 4_000 < len(text) < 8_000
    (tmp_path / f"{_KEY}.json").write_text(text, encoding="utf-8")
    blob = json.dumps(lists, sort_keys=True, separators=(",", ":"), default=str)
    expected = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
    assert kas_mcp_lazy_launch.list_generation(_KEY) == expected


def test_a_launcher_that_never_answers_does_not_hold_the_shared_ask(tmp_path, monkeypatch) -> None:
    """The ask every start of a key joins asks the next launcher after a silent one.

    A launcher that accepts and never answers held the shared ask for good: every
    later start waited its whole ``ASK_WAIT_SECS`` and the next launcher was never asked.
    """
    import asyncio

    from kiro_crew import kas_mcp_lazy
    from kiro_crew.acp import kas_mcp_list_ask
    from kiro_crew.testing.wait import finished

    monkeypatch.chdir(tmp_path)  # short socket paths
    monkeypatch.setattr(kas_mcp_list_ask, "ASK_WAIT_SECS", 0.05)  # flake-ok: the bound under test
    monkeypatch.setattr(kas_mcp_lazy, "_ASK_ANSWER_SECS", 0.05)  # flake-ok: the bound under test
    monkeypatch.setattr(kas_mcp_list_ask, "running_launchers", lambda key: [Path("a"), Path("b")])

    real_ask_one = kas_mcp_list_ask._ask_one

    async def _ask_one(path: Path):
        if path.name == "b":
            # The silent one was given up on; this one may take as long as the host needs.
            monkeypatch.setattr(kas_mcp_lazy, "_ASK_ANSWER_SECS", 3600.0)  # flake-ok: never reached
        return await real_ask_one(path)

    monkeypatch.setattr(kas_mcp_list_ask, "_ask_one", _ask_one)

    async def _silent(reader, writer) -> None:
        await reader.read()  # until the asker hangs up; never answers

    async def _answers(reader, writer) -> None:
        writer.write(b"1\n")
        await writer.drain()
        writer.close()

    async def _run() -> bool:
        silent = await asyncio.start_unix_server(_silent, "a")
        answers = await asyncio.start_unix_server(_answers, "b")
        ask = kas_mcp_list_ask._shared_ask(_KEY)
        try:
            return await finished(asyncio.shield(ask), "the shared ask")
        finally:
            ask.cancel()  # a held ask would keep the silent launcher's connection open
            silent.close()
            answers.close()

    assert asyncio.run(_run()) is True


def test_a_launcher_that_answers_inside_its_own_wait_is_heard(tmp_path, monkeypatch) -> None:
    """The ask waits for a launcher as long as the launcher waits for its server.

    A server whose answers come after a start's ``ASK_WAIT_SECS`` but inside the
    launcher's ``_ASK_ANSWER_SECS`` still gives the starts that join the ask its lists.
    """
    import asyncio

    from kiro_crew import kas_mcp_lazy
    from kiro_crew.acp import kas_mcp_list_ask
    from kiro_crew.testing.wait import finished

    monkeypatch.chdir(tmp_path)  # short socket paths
    monkeypatch.setattr(kas_mcp_list_ask, "ASK_WAIT_SECS", 0.05)  # flake-ok: a start's wait
    monkeypatch.setattr(kas_mcp_lazy, "_ASK_ANSWER_SECS", 3600.0)  # flake-ok: never reached
    monkeypatch.setattr(kas_mcp_list_ask, "running_launchers", lambda key: [Path("a")])

    async def _slow(reader, writer) -> None:
        # nosemgrep: kirocrew.test-sleep-as-barrier -- the slow server's answer delay is the test's input: past a start's wait, inside the launcher's; no state marks that point
        await asyncio.sleep(0.3)  # flake-ok: past a start's wait, inside the launcher's
        writer.write(b"1\n")
        await writer.drain()
        writer.close()

    async def _run() -> bool:
        server = await asyncio.start_unix_server(_slow, "a")
        ask = kas_mcp_list_ask._shared_ask(_KEY)
        try:
            return await finished(asyncio.shield(ask), "the shared ask")
        finally:
            ask.cancel()
            server.close()

    assert asyncio.run(_run()) is True


def test_a_record_as_large_as_a_launcher_keeps_gives_its_generation(tmp_path: Path) -> None:
    """A catalog of a few hundred KB is a real one, and its change must be seen."""
    from kiro_crew import kas_mcp_lazy

    seen = set()
    for name in ("before", "after"):
        lists: dict = {}
        for page in range(kas_mcp_lazy.MAX_LISTS):
            result = {"tools": [{"name": name, "description": "d" * (300 << 10)}]}
            if kas_mcp_lazy.within_bounds(lists, f"tools/list\0{page}", result):
                lists[f"tools/list\0{page}"] = result
        assert len(lists) > 1
        text = json.dumps({"init": {}, "lists": lists})
        _record_path(tmp_path).write_text(text, encoding="utf-8")
        seen.add(_generation(tmp_path))
    assert len(seen) == 2 and "0" not in seen
