"""Nothing the gateway opens on a live store may drop its own SQLite locks on it.

On POSIX, closing ANY descriptor of a file releases every record lock the process
holds on that file. The gateway holds ``<data home>/memory.db`` open through its memory
store, so a plain open and close of it inside the gateway (the dashboard file viewer
reading a ``memory.db`` path) leaves the store writing with no lock another process can
see. That process's next close may then checkpoint and delete the ``-wal`` the store
still writes through, and the database splits. The Knowledge library and the named
memory stores are held open the same way, and the dashboard export and an app's
snapshot read them inside the gateway.

Every test uses a real SQLite file under the per-test data home. Lock state is read by
a separate process, because a process never sees its own record locks as a conflict.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import select
import sqlite3
import subprocess
import sys
import tarfile
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew import portability, snapshot
from kiro_crew.apps import host_exports_sdk
from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard import handlers
from kiro_crew.dashboard.handlers import files
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout
from kiro_crew.vector_memory import VectorMemoryStore

fcntl = pytest.importorskip("fcntl", reason="POSIX record locks")

#: SQLite's shared-lock range on the database file (PENDING_BYTE + 2, 510 bytes),
#: which a WAL connection holds while it is open.
_DB_SHARED = (0x40000002, 510)
#: The ``-shm`` byte every connection of a WAL database holds a read lock on.
_SHM_DMS = (128, 1)

pytestmark = pytest.mark.xdist_group(name="memory_db_descriptor_locks")

#: One interpreter handles all probes, opening and closing fresh descriptors each time.
_PROBE = """
import errno, fcntl, json, os, sqlite3, sys
for line in sys.stdin:
    op, path, start, length = json.loads(line)
    try:
        if op == 'lock':
            fd = os.open(path, os.O_RDWR)
            try:
                try:
                    fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, length, start)
                    value = False
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    value = True
            finally:
                os.close(fd)
        else:
            conn = sqlite3.connect(path)
            try:
                value = repr(sorted(row[0] for row in conn.execute('SELECT title FROM items')))
            finally:
                conn.close()
        reply = {'value': value, 'pid': os.getpid()}
    except Exception as error:
        reply = {'error': repr(error)}
    print(json.dumps(reply), flush=True)
"""


@pytest.fixture(scope="module")
def lock_probe(tmp_path_factory):
    folder = tmp_path_factory.mktemp("lock-probe")
    with subprocess.Popen(
        [sys.executable, "-I", "-u", "-c", _PROBE],
        cwd=folder,
        env={**os.environ, "KIROCREW_HOME": str(folder / "home")},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as probe:

        def request(op, path, span=(0, 0)):
            probe.stdin.write((json.dumps([op, str(path), *span]) + "\n").encode())
            probe.stdin.flush()
            ready, _, _ = select.select([probe.stdout], [], [], default_timeout())
            assert ready, "the lock probe did not answer"
            line = probe.stdout.readline()
            assert line, f"the lock probe exited with {probe.poll()}"
            reply = json.loads(line)
            assert "error" not in reply, reply
            assert reply["pid"] == probe.pid != os.getpid()
            return reply["value"]

        try:
            yield request
        finally:
            probe.stdin.close()
            try:
                probe.wait(timeout=default_timeout())
            finally:
                if probe.poll() is None:
                    probe.kill()
                    probe.wait(timeout=default_timeout())


def _locks_held(lock_probe, db: Path) -> dict[str, bool]:
    return {
        "memory.db": lock_probe("lock", db, _DB_SHARED),
        "memory.db-shm": lock_probe("lock", Path(f"{db}-shm"), _SHM_DMS),
    }


def test_the_probe_reuses_its_process_and_closes_each_descriptor(tmp_path, lock_probe) -> None:
    path = tmp_path / "probe.db"
    path.touch()
    assert not lock_probe("lock", path, _DB_SHARED)
    with path.open("r+b") as held:
        fcntl.lockf(held, fcntl.LOCK_EX | fcntl.LOCK_NB, _DB_SHARED[1], _DB_SHARED[0])
        assert lock_probe("lock", path, _DB_SHARED)
    assert not lock_probe("lock", path, _DB_SHARED)


@pytest.mark.parametrize("interrupted", [False, True])
def test_snapshot_child_preserves_output_status_and_interrupt_cleanup(
    tmp_path, monkeypatch, caplog, interrupted
) -> None:
    child = MagicMock()
    child.returncode = 7
    child.poll.return_value = None if interrupted else 7
    child.communicate.side_effect = (
        [KeyboardInterrupt(), ("child diagnostic\n", None)]
        if interrupted
        else [("child diagnostic\n", None)]
    )
    popen = MagicMock(return_value=child)
    monkeypatch.setattr(host_exports_sdk.subprocess, "Popen", popen)
    caplog.set_level("INFO", logger=host_exports_sdk.__name__)
    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            host_exports_sdk._snapshot_apart(["destination"], tmp_path)
        child.kill.assert_called_once()
        assert child.communicate.call_count == 2
    else:
        assert host_exports_sdk._snapshot_apart(["destination"], tmp_path) == 7
        child.kill.assert_not_called()
    assert "child diagnostic" in caplog.text
    args, kwargs = popen.call_args
    assert "-P" in args[0]
    assert kwargs["cwd"] == tmp_path
    assert kwargs["env"]["KIROCREW_HOME"] == str(config_dir())
    assert kwargs["creationflags"] == host_exports_sdk.platform_compat._SUBPROCESS_NO_WINDOW


def test_snapshot_child_flushes_its_audit_before_exiting(tmp_path, monkeypatch) -> None:
    log = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)
    monkeypatch.setattr(snapshot, "snapshot_main", lambda argv, **kwargs: 7)
    with pytest.raises(SystemExit) as raised:
        host_exports_sdk._run_snapshot(str(config_dir()), [], tmp_path)
    assert raised.value.code == 7
    log.flush.assert_called_once()


@pytest.fixture()
def gateway_store(opened) -> VectorMemoryStore:
    """The gateway's memory store, open on the data home's ``memory.db``."""
    store = opened(VectorMemoryStore())
    store.init()
    store.set_semantic("pref.editor", "vim", 0.9, "user_explicit")
    assert store.get_semantic("pref.editor") is not None
    return store


@pytest.fixture()
def mock_sel():
    with patch("kiro_crew.sel.sel") as sel:
        sel.return_value = MagicMock()
        yield sel.return_value


_ENDPOINTS = {
    "/api/file-read": (handlers.api_file_read, 400),
    "/api/file-raw": (handlers.api_file_raw, 403),
    "/api/file-download": (handlers.api_file_download, 403),
    "/api/file-stream": (handlers.api_file_stream, 403),
    "/api/file-watch": (handlers.api_file_watch, 403),
}


async def _get(route: str, path: Path) -> int:
    handler, _ = _ENDPOINTS[route]
    app = web.Application()
    app.router.add_get(route, handler)
    async with TestClient(TestServer(as_owner(app))) as client:
        async with client.get(route, params={"path": str(path)}) as resp:
            return resp.status


@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(_ENDPOINTS))
async def test_the_file_api_refuses_the_live_memory_db_and_keeps_its_locks(
    gateway_store, mock_sel, lock_probe, route: str
) -> None:
    db = config_dir() / "memory.db"
    assert _locks_held(lock_probe, db) == {"memory.db": True, "memory.db-shm": True}

    status = await _get(route, db)

    assert status == _ENDPOINTS[route][1]
    assert _locks_held(lock_probe, db) == {"memory.db": True, "memory.db-shm": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["-wal", "-shm"])
async def test_the_file_viewer_refuses_the_live_memory_db_sidecars(
    gateway_store, mock_sel, lock_probe, suffix: str
) -> None:
    db = config_dir() / "memory.db"
    assert Path(f"{db}{suffix}").is_file()

    assert await _get("/api/file-read", Path(f"{db}{suffix}")) == 400
    assert _locks_held(lock_probe, db) == {"memory.db": True, "memory.db-shm": True}


@pytest.mark.asyncio
async def test_the_file_viewer_still_reads_another_database_in_the_data_home(
    gateway_store, mock_sel
) -> None:
    other = config_dir() / "notes.db"
    other.write_bytes(b"SQLite format 3\x00")

    assert await _get("/api/file-read", other) == 200


@pytest.mark.asyncio
async def test_the_python_grep_engine_searches_the_data_home_and_keeps_the_locks(
    gateway_store, mock_sel, lock_probe, monkeypatch
) -> None:
    """The engine a host without a usable ripgrep runs, walking the data home itself."""
    db = config_dir() / "memory.db"
    (config_dir() / "notes.txt").write_text("the editor is vim\n", encoding="utf-8")
    monkeypatch.setattr(files, "_grep_rg_executable", lambda: None)
    assert _locks_held(lock_probe, db) == {"memory.db": True, "memory.db-shm": True}

    app = web.Application()
    app.router.add_post("/api/file-grep", handlers.api_file_grep)
    state = MagicMock()
    state.file_indexes.get.return_value = None
    state.owner_id = ""
    app["state"] = state
    async with TestClient(TestServer(as_owner(app))) as client:
        async with client.post(
            "/api/file-grep", json={"root": str(config_dir()), "q": "vim"}
        ) as resp:
            status, payload = resp.status, await resp.json()

    assert status == 200, payload
    assert payload["engine"] == "python"
    assert [Path(hit["file"]).name for hit in payload["results"]] == ["notes.txt"]
    assert _locks_held(lock_probe, db) == {"memory.db": True, "memory.db-shm": True}


_BOTH = {"database": True, "-shm": True}


def _locks(lock_probe, db: Path) -> dict[str, bool]:
    return dict(zip(("database", "-shm"), _locks_held(lock_probe, db).values(), strict=True))


@pytest.fixture()
def library_store(opened, lock_probe) -> KnowledgeStore:
    """The gateway's Knowledge library, open in the data home, holding one item."""
    db = config_dir() / "workspace" / "knowledge" / "knowledge.db"
    db.parent.mkdir(parents=True)
    store = opened(KnowledgeStore(str(db)))
    store.add_item("kept", "a saved note", "document")
    assert _locks(lock_probe, db) == _BOTH
    return store


@pytest.fixture()
def library(library_store: KnowledgeStore) -> Path:
    return Path(library_store._db_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "-wal", "-shm"])
@pytest.mark.parametrize("route", sorted(_ENDPOINTS))
async def test_the_file_api_refuses_the_live_library_and_keeps_its_locks(
    library: Path, mock_sel, lock_probe, route: str, suffix: str
) -> None:
    status = await _get(route, Path(f"{library}{suffix}"))

    assert status == _ENDPOINTS[route][1]
    assert _locks(lock_probe, library) == _BOTH


@pytest.mark.asyncio
async def test_a_library_write_after_a_view_survives_an_outside_close(
    library: Path, library_store: KnowledgeStore, mock_sel, lock_probe
) -> None:
    """The loss itself: with the locks gone, an outside program's close deletes the -wal."""
    for suffix in ("", "-shm"):
        await _get("/api/file-read", Path(f"{library}{suffix}"))

    def open_and_close() -> str:
        return lock_probe("titles", library)

    assert open_and_close() == "['kept']"
    library_store.add_item("after", "saved after the view", "document")
    assert open_and_close() == "['after', 'kept']"


@pytest.mark.asyncio
async def test_the_file_viewer_still_opens_files_that_are_not_ours(library: Path, mock_sel) -> None:
    """An ordinary file and another database, both beside the library."""
    note = library.parent / "note.md"
    note.write_text("hello", encoding="utf-8")
    other = library.parent / "other.db"
    with closing(sqlite3.connect(other)) as conn:
        conn.execute("CREATE TABLE t(v)")

    for path in (note, other):
        for route in ("/api/file-read", "/api/file-download"):
            assert await _get(route, path) == 200, (route, path)


@pytest.fixture()
def named_store(lock_probe) -> Path:
    """A named memory store's database, held open under WAL by this process."""
    db = config_dir() / "memory_stores" / "helper" / "memory.db"
    db.parent.mkdir(parents=True)
    with closing(snapshot.sqlite3.connect(str(db), isolation_level=None)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE notes(v)")
        conn.execute("INSERT INTO notes VALUES ('kept')")
        assert _locks(lock_probe, db) == _BOTH
        yield db


def _rows(data: bytes, where: Path, query: str) -> list[str]:
    where.write_bytes(data)
    with closing(sqlite3.connect(where)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return [row[0] for row in conn.execute(query)]


@pytest.mark.parametrize("how", ["export", "snapshot"])
def test_a_backup_made_in_the_gateway_carries_the_stores_and_keeps_their_locks(
    library: Path, named_store: Path, tmp_path: Path, monkeypatch, lock_probe, how: str
) -> None:
    monkeypatch.chdir(tmp_path)
    found: dict[str, bytes] = {}
    if how == "export":
        portability.plan_export(include_sessions=True)  # the download's size pass
        assert _locks(lock_probe, library) == _locks(lock_probe, named_store) == _BOTH
        data, _manifest = portability.create_export_zip()
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            found = {n.split("/", 1)[1]: zf.read(n) for n in zf.namelist()}
    else:
        out, scratch = tmp_path / "out", tmp_path / "scratch"
        shadow = scratch / "kiro_crew"  # the child's own working directory
        shadow.mkdir(parents=True)
        marker = tmp_path / "shadow-ran"
        (shadow / "__init__.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
            "raise RuntimeError('the parent working directory was imported')\n",
            encoding="utf-8",
        )
        monkeypatch.syspath_prepend(str(scratch))
        argv = [str(out), "--components", "memory,workspace"]
        assert host_exports_sdk._snapshot_apart(argv, scratch) == 0
        assert not marker.exists()
        with tarfile.open(next(out.glob("*.tar.gz"))) as tar:
            for member in tar.getmembers():
                if member.isfile():
                    found[member.name.split("/", 1)[1]] = tar.extractfile(member).read()

    assert _locks(lock_probe, library) == _BOTH
    assert _locks(lock_probe, named_store) == _BOTH
    copy = tmp_path / "copy.db"
    assert _rows(found["workspace/knowledge/knowledge.db"], copy, "SELECT title FROM items") == [
        "kept"
    ]
    assert _rows(found["memory_stores/helper/memory.db"], copy, "SELECT v FROM notes") == ["kept"]
    assert not [n for n in found if n.endswith(("-wal", "-shm"))]


def test_an_export_that_cannot_take_the_library_stops_and_names_it(
    library: Path, lock_probe
) -> None:
    """A second hard link makes the library unverifiable. It must not just go missing."""
    (library.parent / "alias").hardlink_to(library)

    with pytest.raises(OSError, match="workspace/knowledge/knowledge.db has another hard link"):
        portability.create_export_zip()

    assert _locks(lock_probe, library) == _BOTH


def test_an_export_leaves_out_a_second_name_of_a_live_store_without_opening_it(
    gateway_store, lock_probe
) -> None:
    """Hard links, as some backup tools leave them, under names nothing recognises."""
    db = config_dir() / "memory.db"
    (config_dir() / "workspace").mkdir(exist_ok=True)
    for suffix in ("", "-shm"):
        (config_dir() / "workspace" / f"alias{suffix}").hardlink_to(f"{db}{suffix}")

    data, _manifest = portability.create_export_zip()

    assert _locks(lock_probe, db) == _BOTH
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert not [n for n in zf.namelist() if "alias" in n]


@pytest.mark.asyncio
async def test_a_watch_never_opens_a_live_store_that_takes_the_watched_name(
    library: Path, mock_sel, lock_probe, monkeypatch
) -> None:
    watched = library.parent / "note.md"
    watched.write_text("hello", encoding="utf-8")
    os.utime(watched, (1, 1))  # the watch reads again only when the mtime differs
    asked = asyncio.Event()
    loop = asyncio.get_running_loop()
    real = files._is_live_store_file

    def note_the_refusal(path: str) -> bool:
        live = real(path)
        if live:
            loop.call_soon_threadsafe(asked.set)
        return live

    monkeypatch.setattr(files, "_is_live_store_file", note_the_refusal)
    app = web.Application()
    app.router.add_get("/api/file-watch", handlers.api_file_watch)
    async with TestClient(TestServer(as_owner(app))) as client:
        async with client.get("/api/file-watch", params={"path": str(watched)}) as resp:
            assert resp.status == 200
            await resp.content.readline()  # the first read of the ordinary file
            alias = library.parent / "alias"
            alias.hardlink_to(f"{library}-shm")
            os.replace(alias, watched)  # rename-ok: the test swap
            await asyncio.wait_for(asked.wait(), FALLBACK_TIMEOUT_SECS)
    assert _locks(lock_probe, library) == _BOTH
