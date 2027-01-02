"""A save of either MCP settings file keeps the file it writes, and survives a stop half way.

A running Linux sandbox holds ``<data home>/mcp.json`` and kiro-cli's
``settings/mcp.json`` read-only as files. These tests pin that every gateway writer of the
two keeps the file.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import (
    mcp_cleanup,
    mcp_discovery_config,
    mcp_file_save,
    onboarding_apply,
)
from kiro_crew.acp import session_mcp
from kiro_crew.agent_parts import spec_files
from kiro_crew.atomic_write import on_event_loop, rename_with_retry
from kiro_crew.dashboard.handlers import mcp as mcp_page
from kiro_crew.dashboard.handlers import mcp_config_files
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

fcntl = pytest.importorskip("fcntl", reason="the file seal is Linux only")
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the file seal is Linux only")

BEFORE = {"mcpServers": {"old": {"command": "/bin/true", "args": ["x" * 200]}}}
AFTER = {"mcpServers": {"new": {"command": "/bin/false"}}}


def _text(data: dict) -> bytes:
    return (json.dumps(data, indent=2) + "\n").encode()


@pytest.fixture
def files(tmp_path, monkeypatch):
    """The two files, written, in homes of this test."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / ".kiro"))
    store, shared = mcp_config_files._kirocrew_mcp_json(), mcp_config_files._global_mcp_json()
    monkeypatch.setenv("KIRO_HOME", str(shared.parent.parent))
    for path in (store, shared):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_text(BEFORE))
        path.chmod(0o600)
    return store, shared


def _notes(path: Path) -> list[Path]:
    return list(mcp_file_save._sealed()[path].parent.glob("rewrite-*"))


WRITERS = {
    "page saves its store": (0, lambda p: mcp_config_files._atomic_write(p, AFTER)),
    "page saves the shared file": (1, lambda p: mcp_config_files._atomic_write(p, AFTER)),
    "page writes the shared file": (1, lambda p: mcp_page._write_mcp_json(AFTER)),
    "agent spec writer": (1, lambda p: spec_files._atomic_json_write(p, AFTER)),
    "setup cleanup": (1, lambda p: mcp_cleanup._replace_mcp_json(_text(AFTER).decode())),
    "import from another product": (0, lambda p: onboarding_apply._write_json(p, AFTER)),
}


@pytest.mark.parametrize("name", WRITERS)
def test_every_gateway_save_keeps_the_file(files, name):
    which, save = WRITERS[name]
    path = files[which]
    before = path.stat().st_ino
    save(path)
    assert json.loads(path.read_bytes()) == AFTER
    assert path.stat().st_ino == before
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert _notes(path) == []


def _interrupt_save(path, new, patch, state):
    """Interrupt the real writer at a particular publication boundary."""
    write, cut = mcp_file_save._write_all, os.ftruncate
    calls = 0

    def write_until(fd, data, target):
        nonlocal calls
        calls += 1
        if state == "note" and calls == 1 or state == "before-first-byte" and calls == 3:
            raise SystemExit
        if state == "body" and calls == 2:
            write(fd, data[: len(data) // 2], target)
            raise SystemExit
        write(fd, data, target)
        if state == "mark" and calls == 1:
            raise SystemExit

    def cut_until(fd, size):
        if state == "before-cut":
            raise SystemExit
        cut(fd, size)
        if state == "after-cut":
            raise SystemExit

    patch.setattr(mcp_file_save, "_write_all", write_until)
    patch.setattr(os, "ftruncate", cut_until)
    if state == "complete":
        unlink = Path.unlink

        def keep_note(note, **kwargs):
            if note.name.startswith("rewrite-"):
                raise SystemExit
            return unlink(note, **kwargs)

        patch.setattr(Path, "unlink", keep_note)
    with pytest.raises(SystemExit):
        mcp_file_save.save_in_place(path, new)


@pytest.mark.parametrize(
    "state", ["note", "mark", "body", "before-cut", "after-cut", "before-first-byte", "complete"]
)
@pytest.mark.parametrize("which", [0, 1], ids=["store", "global"])
@pytest.mark.parametrize("growing", [False, True], ids=["shrink", "grow"])
def test_state_at_interruption(files, monkeypatch, state, which, growing):
    monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=lambda _: None))
    path = files[which]
    scope = (mcp_discovery_config.SCOPE_KIROCREW, mcp_discovery_config.SCOPE_KIRO_GLOBAL)[which]

    def discovered():
        return mcp_discovery_config._load_mcp_json_by_source()[scope]

    old, new = (_text(AFTER), _text(BEFORE)) if growing else (_text(BEFORE), _text(AFTER))
    path.write_bytes(old)
    with monkeypatch.context() as patch:
        _interrupt_save(path, new, patch, state)
    raw = path.read_bytes()
    if state in ("note", "complete"):
        assert raw == (old if state == "note" else new)
    else:
        assert raw.startswith(b"\0")
        with pytest.raises(ValueError):
            json.loads(raw)
    expected = new if state == "complete" else old
    still_open = {os.path.realpath(f"/proc/self/fd/{fd}") for fd in os.listdir("/proc/self/fd")}
    notes = mcp_file_save._sealed()[path].parent
    assert not still_open & {os.path.realpath(path), os.path.realpath(notes)}
    if raw.startswith(b"\0"):
        for read in (
            lambda: session_mcp._read_mcp_settings(path),
            discovered,
            lambda: mcp_file_save.save_in_place(path, new),
        ):
            with pytest.raises(mcp_file_save.HalfSaved):
                read()
    else:
        assert session_mcp._read_mcp_settings(path) == json.loads(expected)
        assert discovered() == json.loads(expected)["mcpServers"]
    assert len(_notes(path)) == 1
    mcp_file_save.finish_interrupted()
    assert path.read_bytes() == expected
    assert not _notes(path)


def test_the_setup_cleanup_takes_the_lock_of_the_page(files, monkeypatch):
    """Two saves into one file at the same time would mix their bytes."""
    path = files[1]
    path.write_bytes(_text({"mcpServers": {"kirocrew-core": {"command": "x"}}}))
    held = []

    def replace(_content):
        with open(mcp_config_files._mcp_lock_path(), "r+", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held.append(True)

    monkeypatch.setattr(mcp_cleanup, "_replace_mcp_json", replace)
    assert mcp_cleanup.clean_stale_managed_mcp() == ["kirocrew-core"]
    assert held == [True]


@pytest.mark.parametrize(
    "edited",
    (_text(BEFORE), b"", b'{"mcpServers": {"mine": {"command": "/bin/true"}}}\n' + b" " * 300),
)
def test_a_change_the_owner_made_after_the_stop_is_kept(files, monkeypatch, edited):
    path = files[0]

    def stop(*_a):
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(mcp_file_save, "_overwrite", stop)
        with pytest.raises(SystemExit):
            mcp_file_save.save_in_place(path, _text(AFTER))
    path.write_bytes(edited)
    mcp_file_save.finish_interrupted()
    assert path.read_bytes() == edited
    assert _notes(files[0]) == []


def test_a_link_is_never_written_through(files, tmp_path):
    store, shared = files
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_bytes(b"{}\n")
    store.unlink()
    store.symlink_to(elsewhere)
    os.link(shared, tmp_path / "second-name.json")
    for path in (store, shared):
        assert mcp_file_save.save_in_place(path, _text(AFTER)) is False
        mcp_config_files._atomic_write(path, AFTER)
        assert json.loads(path.read_bytes()) == AFTER
    assert elsewhere.read_bytes() == b"{}\n"
    assert (tmp_path / "second-name.json").read_bytes() == _text(BEFORE)


def test_everything_else_is_saved_as_before(files, tmp_path, monkeypatch):
    store, shared = files
    other = tmp_path / "project" / "mcp.json"
    other.parent.mkdir()
    other.write_bytes(b"{}")
    assert mcp_file_save.save_in_place(other, b"{}\n") is False
    shared.unlink()
    assert mcp_file_save.save_in_place(shared, b"{}\n") is False
    assert not shared.exists()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(fcntl, "fcntl", lambda *_: pytest.fail("unexpected lease operation"))
    assert mcp_file_save.save_in_place(store, b"{}\n") is False
    assert store.read_bytes() == _text(BEFORE)


def test_a_save_that_fails_puts_the_old_bytes_back(files, monkeypatch):
    path, real, calls = files[1], mcp_file_save._overwrite, []

    def full_disk_once(fd, data, target):
        calls.append(data)
        if len(calls) == 1:
            os.pwrite(fd, data[:30], 0)
            raise OSError(28, "No space left on device")
        real(fd, data, target)

    path.chmod(0o640)
    monkeypatch.setattr(mcp_file_save, "_overwrite", full_disk_once)
    with pytest.raises(OSError, match="No space"):
        mcp_config_files._atomic_write(path, AFTER)
    assert path.read_bytes() == _text(BEFORE)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert _notes(path) == []


def test_cleanup_and_onboarding_refuse_the_unfinished_file(files):
    from kiro_crew.onboarding_scan import _Item

    store, shared = files
    raw = b"\0incomplete"
    shared.write_bytes(raw)
    with pytest.raises(mcp_file_save.HalfSaved):
        mcp_cleanup.clean_stale_managed_mcp()
    assert shared.read_bytes() == raw
    shared.write_bytes(_text(BEFORE))
    store.write_bytes(raw)
    item = _Item("source", "mcp", "new", {"name": "new", "spec": {"command": "test"}})
    with pytest.raises(mcp_file_save.HalfSaved):
        onboarding_apply._write_mcp(item, store.parent, Path.home())
    assert store.read_bytes() == raw


def test_recovery_uses_the_sidecar_of_the_default_shared_registry(files, monkeypatch):
    shared = Path.home() / ".kiro" / "settings" / "mcp.json"
    shared.parent.mkdir(parents=True, exist_ok=True)
    shared.write_bytes(_text(BEFORE))
    with monkeypatch.context() as patch:
        _interrupt_save(shared, _text(AFTER), patch, "mark")
    monkeypatch.setenv("KIRO_HOME", str(Path.home() / "other-kiro-home"))
    overwrite = mcp_file_save._overwrite

    def check_lock(fd, data, path):
        assert path == shared
        with shared.with_suffix(".lock").open("r+", encoding="utf-8") as sidecar:
            with pytest.raises(BlockingIOError):
                fcntl.flock(sidecar, fcntl.LOCK_EX | fcntl.LOCK_NB)
        overwrite(fd, data, path)

    monkeypatch.setattr(mcp_file_save, "_overwrite", check_lock)
    mcp_file_save.finish_interrupted()
    assert shared.read_bytes() == _text(BEFORE)


def test_session_reopens_with_its_checked_reader(files, monkeypatch):
    from kiro_crew import hooks

    path = files[1]
    responses = iter([_text(BEFORE), _text(AFTER), _text(AFTER)])
    monkeypatch.setattr(hooks, "safe_read_file_bytes", lambda *_: next(responses))
    assert session_mcp._read_mcp_settings(path) == AFTER


def test_cleanup_lock_failure_reaches_first_run(files, monkeypatch):
    from kiro_crew.apps import bridges

    def unavailable(*args, **kwargs):
        raise OSError(errno.EBUSY, "lock busy")

    monkeypatch.setattr(bridges, "_mcp_lock", unavailable)
    with pytest.raises(OSError, match="lock busy"):
        mcp_cleanup.clean_stale_managed_mcp()


@pytest.mark.parametrize("make", ["page saves its store", "import from another product"])
def test_the_gateway_that_made_the_file_still_gets_its_lease(files, monkeypatch, make):
    """The record of a new file keeps its inode allocated without counting as an open file."""
    path = files[0]
    _leases_or_skip(path, path_only=True)
    path.unlink()
    WRITERS[make][1](path)
    original = fcntl.fcntl
    answers = []

    def lease(fd, op, arg=0):
        try:
            result = original(fd, op, arg)
        except OSError as exc:
            result = exc.errno
        if op == fcntl.F_SETLEASE and arg == fcntl.F_WRLCK:
            answers.append(result)
        if result == errno.EAGAIN:
            raise OSError(errno.EINVAL, "held open")
        return result

    monkeypatch.setattr(fcntl, "fcntl", lease)
    inode = path.stat().st_ino
    mcp_config_files._atomic_write(path, BEFORE)
    assert answers == [0]
    assert path.stat().st_ino == inode and path.read_bytes() == _text(BEFORE)


def _leases_or_skip(path, *, path_only=False):
    """Skip without write leases or, for *path_only*, where a path-only descriptor stops one."""
    import signal
    import tempfile

    # Probe the same filesystem on an unnamed file, independent of live readers.
    with tempfile.TemporaryFile(dir=path.parent) as file:
        refused = (errno.EINVAL, errno.ENOLCK, errno.EOPNOTSUPP)
        held = None
        if path_only:
            held = os.open(f"/proc/self/fd/{file.fileno()}", os.O_PATH | os.O_CLOEXEC)
            refused += (errno.EAGAIN,)
        try:
            fcntl.fcntl(file, fcntl.F_SETSIG, signal.SIGURG)
            fcntl.fcntl(file, fcntl.F_SETLEASE, fcntl.F_WRLCK)
        except OSError as exc:
            if exc.errno in refused:
                pytest.skip(f"this system refuses the write lease ({exc.strerror})")
            raise
        finally:
            if held is not None:
                os.close(held)


@pytest.mark.parametrize("which", [0, 1])
def test_normal_saves_are_whole_to_another_process(files, tmp_path, which):
    path = files[which]
    _leases_or_skip(path)
    small = _text(AFTER)
    large = _text({"mcpServers": {f"server-{n}": {"command": "test"} for n in range(1000)}})
    path.write_bytes(small)
    stop = tmp_path / "stop"
    script = """
import json, pathlib, sys
path, stop = map(pathlib.Path, sys.argv[1:])
assert json.loads(path.read_bytes())["mcpServers"]
print("ready", flush=True)
small = {"new": {"command": "/bin/false"}}
large = {f"server-{n}": {"command": "test"} for n in range(1000)}
count = 0
while not stop.exists():
    servers = json.loads(path.read_bytes())["mcpServers"]
    if servers != small and servers != large:
        raise ValueError("incomplete registry")
    count += 1
print(count)
"""
    with subprocess.Popen(
        [sys.executable, "-c", script, str(path), str(stop)],
        stdout=subprocess.PIPE,
        encoding="utf-8",
    ) as reader:
        try:
            assert reader.stdout is not None
            assert reader.stdout.readline().strip() == "ready"
            for count in range(12):
                assert mcp_file_save.save_in_place(path, large if count % 2 == 0 else small)

        finally:
            stop.touch()
            result, _ = reader.communicate(timeout=FALLBACK_TIMEOUT_SECS)
    assert reader.returncode == 0 and int(result) > 0


def test_signal_disposition_survives_a_lease_break_in_child(files, tmp_path):
    path = files[0]
    _leases_or_skip(path)
    script = """
import errno, os, signal, sys
from kiro_crew.mcp_file_save import linux_write_lease
signals = (signal.SIGIO, signal.SIGURG)
for sig in signals:
    signal.signal(sig, signal.SIG_DFL)
with open(sys.argv[1], "r+b") as file, linux_write_lease(file.fileno()):
    try:
        os.open(sys.argv[1], os.O_RDONLY | os.O_NONBLOCK)
    except BlockingIOError as exc:
        assert exc.errno == errno.EWOULDBLOCK
    else:
        raise AssertionError("open succeeded during lease")
    assert all(signal.getsignal(s) == signal.SIG_DFL for s in signals)
assert all(signal.getsignal(s) == signal.SIG_DFL for s in signals)
"""
    homes = {key: str(tmp_path / key) for key in ("HOME", "KIROCREW_HOME", "KIRO_HOME")}
    for directory in homes.values():
        Path(directory).mkdir()
    subprocess.run(
        [sys.executable, "-c", script, str(path)],
        env={**os.environ, **homes},
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def test_a_large_registry_is_saved_under_one_lease(files, monkeypatch):
    path = files[1]
    _leases_or_skip(path)
    real = fcntl.fcntl
    operations = []

    def record(fd, cmd, arg):
        result = real(fd, cmd, arg)
        if cmd == fcntl.F_SETLEASE:
            operations.append(arg)
        return result

    monkeypatch.setattr(fcntl, "fcntl", record)
    large = _text({"mcpServers": {str(n): {"command": "test"} for n in range(1000)}})
    assert mcp_file_save.save_in_place(path, large)
    assert operations == [fcntl.F_WRLCK, fcntl.F_UNLCK]


def test_gateway_reaches_ready_with_both_registries_unrecoverable(tmp_path, monkeypatch):
    from http.client import HTTPConnection

    from kiro_crew.testing.harness import spawn_feature_gateway

    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_BIND", "127.0.0.1")
    raw = b"\0unfinished"
    paths = []

    def interrupted(env, _cwd):
        for path in (
            Path(env["KIROCREW_HOME"]) / "mcp.json",
            Path(env["KIRO_HOME"]) / "settings" / "mcp.json",
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            paths.append(path)

    with spawn_feature_gateway(
        headless=True, before_spawn=interrupted, fake_kas_engine=False
    ) as gateway:
        client = HTTPConnection("127.0.0.1", gateway.port, timeout=FALLBACK_TIMEOUT_SECS)
        try:
            client.request("GET", "/api/health")
            assert client.getresponse().status == 200
        finally:
            client.close()
        assert [path.read_bytes() for path in paths] == [raw, raw]


def test_a_harness_gateway_leaves_the_real_crew_home_alone(tmp_path, monkeypatch):
    """The harness replaces ``KIROCREW_HOME`` and ``KIRO_HOME``, not ``HOME``."""
    from http.client import HTTPConnection

    from kiro_crew.testing.harness import spawn_feature_gateway

    real = tmp_path / "user" / ".kiro" / "crew"
    real.mkdir(parents=True)
    (real / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("KIROCREW_BIND", "127.0.0.1")

    def seen():
        return {p: (p.stat().st_mtime_ns, p.is_file() and p.read_bytes()) for p in tree()}

    def tree():
        return [real, *real.rglob("*")]

    before = seen()
    with spawn_feature_gateway(headless=True, fake_kas_engine=False) as gateway:
        client = HTTPConnection("127.0.0.1", gateway.port, timeout=FALLBACK_TIMEOUT_SECS)
        try:
            client.request("GET", "/api/health")
            assert client.getresponse().status == 200
        finally:
            client.close()
        assert (gateway.home / "config-provenance").is_dir()
    assert seen() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [0, 1])
@pytest.mark.parametrize("damaged", [False, True])
async def test_page_save_names_the_repair_then_works_after_move(files, which, damaged, monkeypatch):
    from config_pending_helpers import dashboard_refusal_layer
    from handlers_mcp_coverage_helpers import _request

    from kiro_crew.dashboard.handlers import mcp_custom

    layer = dashboard_refusal_layer()

    path = files[which]
    raw = b"\0unfinished\xff"
    path.write_bytes(raw)
    monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=lambda _: None))
    note = mcp_file_save._sealed()[path]
    note.parent.mkdir(parents=True, exist_ok=True)
    if damaged:
        note.write_bytes(b"bad note")
    mcp_file_save.finish_interrupted()
    assert note.exists() == damaged
    for read in (lambda: session_mcp._read_mcp_settings(path), mcp_cleanup.mcp_scope_muted_aliases):
        with pytest.raises(mcp_file_save.HalfSaved) as refusal:
            read()
    body: dict
    if which == 0:
        save, body = mcp_custom.api_mcp_custom_add, {"servers": {"weather": {"command": "weather"}}}
    else:
        save, body = mcp_page.api_mcp_toggle_tool, {
            "server": "old",
            "tool": "status",
            "enabled": False,
        }
    response = await layer(_request(body), save)
    message = str(refusal.value)
    advice = (
        f"{path}: a save was cut short. Restart Kiro Crew to get the earlier version back. "
        "If that does not help, move this file away and add your servers again"
    )
    if which == 0:
        assert message.startswith(advice + ", ") and message.endswith(".")
    else:
        assert message == advice + "."
    assert response.status == 409
    assert json.loads(response.body) == {"code": "config_unreadable", "error": message}
    assert path.read_bytes() == raw
    # The list answers with the same repair, and the route that names bad files names this one.
    listed = await layer(_request(method="GET"), mcp_page.api_mcp_servers)
    assert (listed.status, json.loads(listed.body)) == (409, json.loads(response.body))
    named = await layer(_request(method="GET"), mcp_config_files.api_mcp_unreadable_files)
    assert named.status == 200
    assert json.loads(named.body)["files"] == [
        {"file": mcp_config_files._shown_path(path), "reason": refusal.value.reason}
    ]
    if damaged:
        assert note.read_bytes() == b"bad note"
    moved = path.with_suffix(".unfinished")
    rename_with_retry(path, moved)
    response = await save(_request(body))
    assert response.status == 200, response.text
    assert moved.read_bytes() == raw
    servers = json.loads(path.read_bytes())["mcpServers"]
    if which == 0:
        assert servers["weather"]["command"] == "weather"
    else:
        assert servers["old"]["disabledTools"] == ["status"]
    mcp_file_save.finish_interrupted()
    assert note.exists() == damaged


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route, method, body",
    [
        ("api_mcp_toggle", "POST", {"name": "old", "enabled": False}),
        ("api_mcp_toggle_tool", "POST", {"server": "old", "tool": "status", "enabled": False}),
        ("api_mcp_toggle_all", "POST", {"enabled": False}),
        ("api_mcp_server_detail", "DELETE", None),
        ("api_mcp_server_detail", "PUT", {"command": "/bin/true"}),
        ("api_mcp_sync", "POST", None),
    ],
)
async def test_page_waits_for_the_shared_file_off_the_event_loop(
    files, route, method, body, monkeypatch
):
    from config_pending_helpers import dashboard_refusal_layer
    from handlers_mcp_coverage_helpers import _request

    settle, on_loop = mcp_file_save.read_settled, []

    def read_settled(path, read):
        if path == files[1]:
            on_loop.append(on_event_loop())
        return settle(path, read)

    files[1].write_bytes(b"\0unfinished")
    monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(mcp_file_save, "read_settled", read_settled)
    request = _request(body, method=method, match_info={"name": "old"})
    response = await dashboard_refusal_layer()(request, getattr(mcp_page, route))
    assert response.status == 409, response.text
    assert on_loop and not any(on_loop)


@pytest.mark.asyncio
async def test_a_read_on_the_event_loop_refuses_without_a_pause(files, monkeypatch):
    path, reads, pauses = files[1], [], []
    path.write_bytes(b"\0unfinished")
    monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=pauses.append))

    def read():
        reads.append(1)
        return path.read_bytes()

    with pytest.raises(mcp_file_save.HalfSaved):
        mcp_file_save.read_settled(path, read)
    assert (len(reads), pauses) == (3, [])
    path.write_bytes(_text(AFTER))
    assert mcp_file_save.read_settled(path, read) == _text(AFTER)


def test_the_suite_keeps_notes_out_of_the_real_home():
    """A test that fakes only ``KIROCREW_HOME`` must not touch the account's own folder."""
    real = (Path.home() / ".kiro" / "crew").resolve()
    existed = (real / "config-provenance").exists()
    notes = set(mcp_file_save._sealed().values())
    assert len(notes) >= 2 and not any(note.is_relative_to(real) for note in notes)
    mcp_file_save.finish_interrupted()
    assert all(note.parent.is_dir() for note in notes)
    assert (real / "config-provenance").exists() == existed


@pytest.mark.parametrize("linked_dir", [".kiro", ".kiro/crew"])
def test_the_suite_keeps_notes_out_of_a_linked_operator_home(
    files, tmp_path, monkeypatch, linked_dir
):
    import conftest_floor_home

    home = tmp_path / "operator"
    link = home / linked_dir
    target = tmp_path / "target"
    link.parent.mkdir(parents=True)
    target.mkdir()
    link.symlink_to(target, target_is_directory=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(conftest_floor_home, "_REAL_USER_HOME", home)

    shared = files[1]
    with monkeypatch.context() as patch:
        _interrupt_save(shared, _text(AFTER), patch, "mark")
    assert mcp_file_save._sealed()[shared].is_file()
    assert not list(target.rglob("rewrite-*"))


def test_other_data_home_can_read_and_finish_the_shared_save(files, tmp_path, monkeypatch):
    shared = files[1]
    shared_notes = Path.home() / ".kiro" / "crew" / "config-provenance"
    assert not shared_notes.parent.exists()
    with monkeypatch.context() as patch:
        _interrupt_save(shared, _text(AFTER), patch, "mark")
    (note,) = shared_notes.glob("rewrite-*")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "second-home"))
    with pytest.raises(mcp_file_save.HalfSaved):
        session_mcp._global_settings()
    mcp_file_save.finish_interrupted()
    assert shared.read_bytes() == _text(BEFORE) and not note.exists()


def test_read_only_registry_does_not_block_the_other_recovery(files, monkeypatch, caplog):
    for path in files:
        with monkeypatch.context() as patch:
            _interrupt_save(path, _text(AFTER), patch, "mark")
    first, second = files
    raw = first.read_bytes()
    real = os.open

    def read_only(path, flags, *args, **kwargs):
        if Path(path) == first and flags & os.O_RDWR:
            raise PermissionError("registry is read-only")
        return real(path, flags, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", read_only)
        mcp_file_save.finish_interrupted()
    assert first.read_bytes() == raw and len(_notes(first)) == 1
    assert "registry is read-only" in caplog.text
    with pytest.raises(ValueError):
        json.loads(raw)
    assert second.read_bytes() == _text(BEFORE)
    mcp_file_save.finish_interrupted()
    assert first.read_bytes() == _text(BEFORE) and not _notes(first)


@pytest.mark.asyncio
@pytest.mark.parametrize("unsupported", [False, True])
async def test_page_disables_server_while_registry_is_open(files, monkeypatch, unsupported):
    from handlers_mcp_coverage_helpers import _request

    path = files[1]
    inode = path.stat().st_ino
    original = fcntl.fcntl
    attempted = threading.Event()
    ticked = threading.Event()

    def lease(fd, op, arg=0):
        if op == fcntl.F_SETLEASE and arg == fcntl.F_WRLCK:
            attempted.set()
            if unsupported:
                raise OSError(errno.EINVAL, "lease unavailable")
        return original(fd, op, arg)

    async def heartbeat():
        await async_wait_until(attempted.is_set)
        ticked.set()

    monkeypatch.setattr(fcntl, "fcntl", lease)
    tick = asyncio.create_task(heartbeat())
    with path.open("rb"):
        reply = await mcp_page.api_mcp_toggle(_request({"name": "old", "enabled": False}))
        assert reply.status == 200, reply.text
        if not unsupported:
            assert ticked.is_set()
    await tick
    assert attempted.is_set() and path.stat().st_ino == inode
    assert session_mcp._read_mcp_settings(path)["mcpServers"]["old"]["disabled"]
    sources = mcp_discovery_config._load_mcp_json_by_source()
    assert sources[mcp_discovery_config.SCOPE_KIRO_GLOBAL]["old"]["disabled"]


@pytest.mark.parametrize("reader", ["session", "discovery"])
def test_readers_wait_for_a_lease(files, reader, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    path = files[1]
    _leases_or_skip(path)
    refused = threading.Event()
    real_open = os.open

    def opening(name, flags, *args, **kwargs):
        try:
            return real_open(name, flags, *args, **kwargs)
        except BlockingIOError:
            refused.set()
            raise

    def read():
        if reader == "session":
            return session_mcp._read_mcp_settings(path)["mcpServers"]
        return mcp_discovery_config._load_mcp_json_by_source()[
            mcp_discovery_config.SCOPE_KIRO_GLOBAL
        ]

    monkeypatch.setattr(os, "open", opening)
    with ThreadPoolExecutor(1) as pool:
        with path.open("r+b") as file, mcp_file_save.linux_write_lease(file.fileno()):
            future = pool.submit(read)
            assert refused.wait(FALLBACK_TIMEOUT_SECS)  # the reader met the lease
        assert future.result(timeout=FALLBACK_TIMEOUT_SECS) == BEFORE["mcpServers"]


@pytest.mark.asyncio
async def test_an_open_on_the_event_loop_meets_a_lease_without_a_pause(files, monkeypatch):
    from kiro_crew import platform_compat
    from kiro_crew.testing.clock import ManualClock

    path = files[1]
    _leases_or_skip(path)
    clock = ManualClock()
    clock.install(monkeypatch, platform_compat)
    with path.open("r+b") as file, mcp_file_save.linux_write_lease(file.fileno()):
        with pytest.raises(BlockingIOError):
            platform_compat.open_file_no_reparse(path, nonblocking=True)
    assert clock.sleeps == ()


def test_snapshot_stages_a_whole_registry_across_a_save(files, tmp_path, monkeypatch):
    import tarfile

    from kiro_crew import pinned_fs, snapshot

    store = files[0]
    out = tmp_path / "archives"
    copy = pinned_fs.copy_file_pinned
    versions = []

    def save_after_copy(src, dst, **kwargs):
        copied = copy(src, dst, **kwargs)
        if Path(src) == store:
            versions.append(Path(dst).read_bytes())
            if len(versions) == 1:
                assert mcp_file_save.save_in_place(store, _text(AFTER))
        return copied

    monkeypatch.setattr(pinned_fs, "copy_file_pinned", save_after_copy)
    monkeypatch.setattr(mcp_page, "_get_mcp_lock_sync", lambda: pytest.fail("snapshot took lock"))
    assert snapshot.snapshot_main([str(out), "--components", "config"]) == 0
    assert versions == [_text(BEFORE), _text(AFTER), _text(AFTER)]
    (archive,) = out.glob("kirocrew-snapshot-*.tar.gz")
    with tarfile.open(archive) as bundle:
        (member,) = [item for item in bundle if item.name.endswith("/mcp.json")]
        file = bundle.extractfile(member)
        assert file is not None and file.read() == _text(AFTER)


def test_failed_rollback_retains_note_and_mark(files, monkeypatch):
    path = files[0]
    old = _text(AFTER)
    path.write_bytes(old)
    with monkeypatch.context() as patch:

        def full_disk(fd, size):
            raise OSError(errno.ENOSPC, "cannot finish the write")

        patch.setattr(os, "ftruncate", full_disk)
        with pytest.raises(OSError, match="cannot finish the write"):
            mcp_file_save.save_in_place(path, _text(BEFORE))
    interrupted = path.read_bytes()
    assert len(_notes(path)) == 1
    mcp_file_save.finish_interrupted()
    assert path.read_bytes() == old and not _notes(path)
    assert interrupted.startswith(b"\0")


def test_empty_registry_after_first_save(files, monkeypatch):
    path = files[1]
    path.write_bytes(b"")
    assert session_mcp._read_mcp_settings(path) == {}
    with monkeypatch.context() as patch:
        _interrupt_save(path, _text(AFTER), patch, "complete")
    assert session_mcp._read_mcp_settings(path) == AFTER


def test_other_owner_uses_the_normal_writer(files, monkeypatch):
    path = files[0]
    monkeypatch.setattr(mcp_file_save, "effective_uid", lambda: path.stat().st_uid + 1)
    assert not mcp_file_save.save_in_place(path, _text(AFTER))
    path.write_bytes(b"\0")
    with pytest.raises(mcp_file_save.HalfSaved):
        mcp_file_save.save_in_place(path, _text(AFTER))


def test_note_sync_failure_keeps_original_bytes_and_permissions(files, monkeypatch):
    path = files[1]
    inode = path.stat().st_ino
    path.chmod(0o640)
    note = mcp_file_save._sealed()[path]
    note.parent.mkdir(parents=True, exist_ok=True)
    directory = note.parent.stat()
    real_sync = os.fsync

    def failed_directory_sync(fd):
        if os.path.samestat(os.fstat(fd), directory):
            raise OSError(errno.EIO, "note did not sync")
        return real_sync(fd)

    monkeypatch.setattr(os, "fsync", failed_directory_sync)
    with pytest.raises(OSError, match="note did not sync"):
        mcp_file_save.save_in_place(path, _text(AFTER))
    mcp_file_save.finish_interrupted()
    assert path.read_bytes() == _text(BEFORE) and path.stat().st_ino == inode
    assert not note.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_session_denies_when_its_checked_reader_refuses_the_retry(files, monkeypatch):
    from kiro_crew import hooks

    path = files[1]
    calls = []

    def checked(_name):
        calls.append(_name)
        if len(calls) == 1:
            return b"{"
        raise PermissionError("the checked read was refused")

    monkeypatch.setattr(hooks, "safe_read_file_bytes", checked)
    with pytest.raises(PermissionError, match="the checked read was refused"):
        session_mcp._read_mcp_settings(path)
    assert len(calls) == 2


def test_reader_waits_for_a_complete_version_without_a_lease(files, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    path = files[1]
    real_write = mcp_file_save._write_all
    real_fcntl = fcntl.fcntl
    marked = threading.Event()
    read_mark = threading.Event()

    def unsupported(fd, op, arg=0):
        if op == fcntl.F_SETLEASE:
            raise OSError(errno.EINVAL, "lease unavailable")
        return real_fcntl(fd, op, arg)

    def write(fd, data, name):
        real_write(fd, data, name)
        if data == b"\0":
            marked.set()
            assert read_mark.wait(FALLBACK_TIMEOUT_SECS)

    def read():
        raw = path.read_bytes()
        if raw.startswith(b"\0"):
            read_mark.set()
        return raw

    monkeypatch.setattr(fcntl, "fcntl", unsupported)
    monkeypatch.setattr(mcp_file_save, "_write_all", write)
    with ThreadPoolExecutor(1) as pool:
        save = pool.submit(mcp_file_save.save_in_place, path, _text(AFTER))
        assert marked.wait(FALLBACK_TIMEOUT_SECS)
        assert mcp_file_save.read_settled(path, read) == _text(AFTER)
        assert save.result(timeout=FALLBACK_TIMEOUT_SECS)


def test_recovery_prepares_private_note_folders_before_the_first_save(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    live, shared = tmp_path / "crew", tmp_path / ".kiro" / "crew"
    monkeypatch.setenv("KIROCREW_HOME", str(live))
    mcp_file_save.finish_interrupted()
    for parent in (live, shared):
        assert stat.S_IMODE(parent.stat().st_mode) == 0o700
        assert stat.S_IMODE((parent / "config-provenance").stat().st_mode) == 0o700
        assert not (parent / "mcp.json").exists()


def test_an_instance_with_its_own_kiro_home_keeps_its_notes_in_its_data_home(tmp_path, monkeypatch):
    data = tmp_path / "instance"
    path = data / "kiro" / "settings" / "mcp.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(_text(BEFORE))
    for key, value in {"HOME": tmp_path, "KIROCREW_HOME": data, "KIRO_HOME": data / "kiro"}.items():
        monkeypatch.setenv(key, str(value))
    with monkeypatch.context() as patch:
        _interrupt_save(path, _text(AFTER), patch, "body")
    assert mcp_file_save._sealed()[path].parent == data / "config-provenance"
    mcp_file_save.finish_interrupted()
    assert path.read_bytes() == _text(BEFORE) and _notes(path) == []
    assert not (tmp_path / ".kiro").exists()


def test_an_alias_check_refuses_an_unfinished_store(files):
    store, shared = files
    shared.write_bytes(_text({"mcpServers": {"npm:@a/b": {"disabledTools": ["t"]}}}))
    store.write_bytes(b"\0" + _text({"mcpServers": {"a-b": {"command": "/bin/true"}}})[1:])
    with pytest.raises(mcp_file_save.HalfSaved):
        session_mcp.session_mcp_disabled_tools(None)


@pytest.mark.parametrize("which", [0, 1], ids=["store", "global"])
def test_a_home_reached_through_a_link_saves_and_recovers(tmp_path, monkeypatch, which):
    """Many Linux hosts link ``/home/<name>`` to another disk."""
    real = tmp_path / "disk"
    (real / ".kiro" / "crew" / "config-provenance").mkdir(parents=True)
    home = tmp_path / "home"
    home.symlink_to(real)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIRO_HOME", str(home / ".kiro"))
    path = (mcp_config_files._kirocrew_mcp_json, mcp_config_files._global_mcp_json)[which]()
    monkeypatch.setenv("KIRO_HOME", str(mcp_config_files._global_mcp_json().parent.parent))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_text(BEFORE))
    inode = path.stat().st_ino
    with monkeypatch.context() as patch:
        _interrupt_save(path, _text(AFTER), patch, "body")
    mcp_file_save.finish_interrupted()
    assert path.read_bytes() == _text(BEFORE)
    assert mcp_file_save.save_in_place(path, _text(AFTER))
    assert path.read_bytes() == _text(AFTER) and path.stat().st_ino == inode
    assert not list((real / ".kiro" / "crew" / "config-provenance").iterdir())


def test_a_mixed_read_that_is_not_text_is_read_again(files):
    """A read can end inside a character; the next one shows the whole file."""
    path = files[1]
    reads = iter([b'{"a": "\xc3', b"\0", _text(AFTER), _text(AFTER)])
    whole = mcp_file_save.read_settled(path, lambda: next(reads).decode("utf-8"))
    assert json.loads(whole) == AFTER
    with pytest.raises(UnicodeDecodeError):  # an owner's file in another encoding stays refused
        mcp_file_save.read_settled(path, lambda: b"\xff\xfe{".decode("utf-8"))


def test_an_ordinary_read_does_not_pause(files, monkeypatch):
    monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=pytest.fail))
    assert mcp_cleanup.mcp_scope_muted_aliases() == frozenset()


def test_an_app_can_be_removed_while_a_save_is_unfinished(files, monkeypatch):
    from kiro_crew.apps import bridges_mcp

    path = files[1]
    path.write_bytes(b"\0half")
    monkeypatch.setattr(bridges_mcp, "_LEGACY_SHARED_MCP_PATH", path)
    assert bridges_mcp._scrub_legacy_shared_mcp("someapp") == 0
    assert path.read_bytes() == b"\0half"


@pytest.mark.parametrize("dropped", [{}, {"old": {"command": "gone"}}])
def test_doctor_names_the_repair_and_goes_on(files, monkeypatch, capsys, dropped):
    from kiro_crew import mcp_dropped_servers
    from kiro_crew.doctor_checks import mcp as doctor

    monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(mcp_dropped_servers, "load_dropped", lambda: dropped)
    files[0].write_bytes(b"\0unfinished")
    issues: list[str] = []
    doctor._doctor_dropped_mcp_servers(issues)
    assert issues == ["An MCP settings file could not be read"]
    assert "Restart Kiro Crew to get" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("reader", ["text", "json"])
def test_registry_readers_repeat_a_changed_read(files, monkeypatch, reader):
    from kiro_crew.user_json import read_user_json_object

    path = files[0]
    versions = iter([_text(BEFORE), _text(AFTER), _text(AFTER)])
    if reader == "text":
        monkeypatch.setattr(Path, "read_text", lambda p, *, encoding: next(versions).decode())
        assert json.loads(mcp_file_save.read_mcp_text(path)) == AFTER
    else:
        monkeypatch.setattr(Path, "read_bytes", lambda p: next(versions))
        assert read_user_json_object(path) == (AFTER, True)


@pytest.mark.parametrize("busy", [True, False])
def test_json_reader_reports_unavailable_registry(files, monkeypatch, caplog, busy):
    from kiro_crew.user_json import read_user_json_object

    path = files[0]
    if busy:

        def read_bytes(_path):
            raise BlockingIOError(errno.EAGAIN, "settings busy")

        monkeypatch.setattr(Path, "read_bytes", read_bytes)
        error = BlockingIOError
    else:
        path.write_bytes(b"\0pending")
        monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=lambda _: None))
        error = mcp_file_save.HalfSaved
    assert read_user_json_object(path) == ({}, False)
    assert str(path) in caplog.text
    with pytest.raises(error):
        read_user_json_object(path, settled=True)


@pytest.mark.parametrize(
    "reader",
    [
        "rewriter",
        "owned",
        "folder",
        "bridges",
        "audit",
        "ownership",
        "token",
        "oauth",
        "names",
        "probe",
        "page",
        "secrets",
        "card",
        "footprint",
    ],
)
def test_each_registry_reader_handles_an_unsettled_version(files, tmp_path, monkeypatch, reader):
    from kiro_crew import agent, mcp_discovery, mcp_oauth_discovery, tool_grant_launch_audit
    from kiro_crew.apps import bridges_agents
    from kiro_crew.connections import access_token, ownership
    from kiro_crew.dashboard import change_cards_readers
    from kiro_crew.dashboard.handlers import gateway_footprint, mcp_probe, secrets_usage
    from kiro_crew.mcp_gateway import folder_use, launch_approval, owned_targets, rewriter

    shared = files[1]
    agents = shared.parent.parent / "agents"
    agents.mkdir(exist_ok=True)
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: agents)
    monkeypatch.setattr(agent, "_kiro_mcp_json", lambda: shared)
    monkeypatch.setattr(mcp_discovery, "_mcp_sources", lambda: [(shared, "shared")])
    monkeypatch.setattr(mcp_discovery, "list_servers", lambda: [])
    monkeypatch.setattr(mcp_oauth_discovery, "_kiro_settings_mcp_json", lambda: shared)
    monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=lambda _: None))
    # Keep the reader in the pending state with otherwise parseable input. An unchecked
    # read would accept the old server, so a parse failure cannot satisfy the assertion.
    checks = []

    def observe(raw):
        checks.append(raw)
        return True

    monkeypatch.setattr(mcp_file_save, "_marked", observe)

    def declared():
        monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", frozenset)
        approvals = launch_approval.LaunchApprovals()
        rewriter.rewrite_agents(
            source_dir=agents,
            overlay_dir=tmp_path / "overlay",
            work_dir=tmp_path / "work",
            socket_path=tmp_path / "socket",
            approvals=approvals,
        )
        return approvals.declared_incomplete

    readers = {
        "rewriter": (declared, True),
        "owned": (lambda: owned_targets.user_defined_names(["other"]), frozenset({"other"})),
        "folder": (lambda: folder_use.read_declarations(agents).complete, False),
        "bridges": (bridges_agents._global_mcp_specs, bridges_agents.AmbientMcpUnreadable),
        "audit": (lambda: tool_grant_launch_audit._servers_in(shared, follow_links=True), None),
        "ownership": (lambda: "shared" in ownership.spec_census()[1], True),
        "token": (access_token._read_store_servers, mcp_file_save.HalfSaved),
        "oauth": (mcp_oauth_discovery._servers_from_settings_registry, {}),
        "names": (
            lambda: mcp_discovery_config._mcp_names_from_file(shared),
            mcp_file_save.HalfSaved,
        ),
        "probe": (mcp_probe._read_global_mcps, mcp_file_save.HalfSaved),
        "page": (mcp_config_files._read_global_mcp_text, mcp_file_save.HalfSaved),
        "secrets": (
            lambda: secrets_usage._scan_mcp_servers({}, frozenset()),
            mcp_file_save.HalfSaved,
        ),
        "card": (lambda: change_cards_readers._mcp_global_entry("old"), (False, None)),
        "footprint": (lambda: gateway_footprint._settings_rows(shared), {}),
    }
    read, expected = readers[reader]
    if isinstance(expected, type):
        with pytest.raises(expected):
            read()
    else:
        assert read() == expected
    assert len(checks) >= 2


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["read-only", "read-lease"])
async def test_page_preserves_registry_on_write_open_failure(files, tmp_path, held):
    from config_pending_helpers import dashboard_refusal_layer
    from handlers_mcp_coverage_helpers import _request

    from kiro_crew.dashboard.handlers import mcp_custom

    path = files[0]
    before, inode = path.read_bytes(), path.stat().st_ino
    process = None
    if held == "read-only":
        path.chmod(0o400)
        if os.access(path, os.W_OK):
            pytest.skip("the test account can write a mode-0400 file")
    else:
        _leases_or_skip(path)
        ready = tmp_path / "reader-ready"
        script = """
import fcntl, signal, sys
from pathlib import Path
with Path(sys.argv[1]).open("rb") as stream:
    fcntl.fcntl(stream, fcntl.F_SETSIG, signal.SIGURG)
    fcntl.fcntl(stream, fcntl.F_SETLEASE, fcntl.F_RDLCK)
    Path(sys.argv[2]).touch()
    sys.stdin.buffer.read(1)
"""
        process = subprocess.Popen(
            [sys.executable, "-c", script, str(path), str(ready)],
            cwd=tmp_path,
            stdin=subprocess.PIPE,
        )
    try:
        if process is not None:
            await async_wait_until(ready.exists)
        request = _request({"servers": {"weather": {"command": "weather"}}})
        with pytest.raises(mcp_page.McpConfigWriteFailed) as failure:
            await dashboard_refusal_layer()(request, mcp_custom.api_mcp_custom_add)
        assert failure.value.status == 500
        assert json.loads(failure.value.text)["code"] == "config_write_failed"
        assert path.stat().st_ino == inode and path.read_bytes() == before
    finally:
        if process is not None:
            process.communicate(input=b"x", timeout=FALLBACK_TIMEOUT_SECS)


@pytest.mark.parametrize("failure", ["unfinished", "busy"])
def test_snapshot_refusal_preserves_last_good_archive(
    files, tmp_path, monkeypatch, capsys, failure
):
    from kiro_crew import pinned_fs, snapshot

    store = files[0]
    out = tmp_path / "archives"
    args = [str(out), "--components", "config", "--keep", "1"]
    assert snapshot.snapshot_main(args) == 0
    (old,) = out.glob("*.tar.gz")
    old_bytes = old.read_bytes()
    events = []
    monkeypatch.setattr(snapshot, "_audit", lambda *args, **kw: events.append(args))
    if failure == "busy":
        copy = pinned_fs.copy_file_pinned

        def busy(src, *args, **kwargs):
            if Path(src) == store:
                raise BlockingIOError(errno.EAGAIN, "file busy", src)
            return copy(src, *args, **kwargs)

        monkeypatch.setattr(pinned_fs, "copy_file_pinned", busy)
    else:
        store.write_bytes(b"\0unfinished")
        monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=lambda _: None))
    assert snapshot.snapshot_main(args) == 1
    assert any(event[0] == "snapshot_rejected" for event in events)
    assert str(store) in capsys.readouterr().out
    assert list(out.glob("*.tar.gz")) == [old] and old.read_bytes() == old_bytes


def test_snapshot_previews_and_refused_options_preserve_pending_save(files, tmp_path, monkeypatch):
    from kiro_crew import snapshot

    store = files[0]
    archives = tmp_path / "archives"
    artifacts = store.parent / "artifacts"
    artifacts.mkdir()
    (artifacts / "report.txt").write_text("archive fixture", encoding="utf-8")
    assert snapshot.snapshot_main([str(archives), "--components", "config,artifacts"]) == 0
    (archive,) = archives.glob("*.tar.gz")
    with monkeypatch.context() as patch:
        _interrupt_save(store, _text(AFTER), patch, "body")
    note = mcp_file_save._sealed()[store]
    pending = store.read_bytes(), note.read_bytes()
    for action, args, code in (
        (snapshot.snapshot_main, [str(archives), "--list"], 0),
        (snapshot.snapshot_main, [str(archives), "--keep", "0"], 1),
        (snapshot.restore_main, ["--list-components"], 0),
        (
            snapshot.restore_main,
            [str(archive), "--mode", "merge", "--components", "artifacts", "--force"],
            1,
        ),
        (snapshot.restore_main, [str(archive), "--dry-run", "--mode", "merge", "--force"], 0),
    ):
        assert action(args) == code
        assert (store.read_bytes(), note.read_bytes()) == pending
    assert snapshot.restore_main([str(archive), "--mode", "merge", "--force"]) == 0
    assert not note.exists() and store.read_bytes() == _text(BEFORE)
    with monkeypatch.context() as patch:
        _interrupt_save(store, _text(AFTER), patch, "body")
    assert snapshot.snapshot_main([str(archives), "--components", "config"]) == 0
    assert not note.exists() and store.read_bytes() == _text(BEFORE)


def test_utf32_big_endian_keeps_its_encoding_diagnostic(files, monkeypatch, caplog):
    from codecs import BOM_UTF32_BE

    from kiro_crew.user_json import read_user_json_object

    path = files[0]
    raw = BOM_UTF32_BE + "{}".encode("utf-32-be")
    path.write_bytes(raw)
    monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=pytest.fail))
    assert read_user_json_object(path, settled=True) == ({}, False)
    assert "UTF-32" in caplog.text
    with pytest.raises(UnicodeDecodeError):
        mcp_file_save.read_mcp_text(path)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["capability", "discover"])
@pytest.mark.parametrize("when", ["before-install", "during-install"])
@pytest.mark.parametrize("which", [0, 1], ids=["store", "shared"])
async def test_capability_install_reports_an_unfinished_registry(
    files, monkeypatch, route, when, which
):
    from unittest.mock import AsyncMock, MagicMock

    from config_pending_helpers import dashboard_refusal_layer
    from handlers_mcp_coverage_helpers import _request

    from kiro_crew.apps import dependencies
    from kiro_crew.dashboard.handlers import agents, mcp_discover

    if when == "before-install":
        files[which].write_bytes(b"\0unfinished")
    monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(mcp_page, "_agent_home_not_owned", lambda _: None)
    agent_spec = files[0].with_name("agent.json")
    agent_spec.write_bytes(b'{"mcpServers": {}}')
    monkeypatch.setattr(agents, "_installed_agent_config", lambda: agent_spec)
    monkeypatch.setattr(agents, "_capability_manager", MagicMock())
    monkeypatch.setattr(mcp_discover, "_get_registry", MagicMock())

    def mark_during_install(*args):
        files[which].write_bytes(b"\0unfinished")
        return SimpleNamespace(ok=True)

    install = AsyncMock(side_effect=mark_during_install)
    monkeypatch.setattr(dependencies, "install_for_person", install)
    if route == "capability":
        handler, body = agents.api_capability_mcp_install, {"server_id": "example"}
    else:
        handler, body = mcp_discover.api_mcp_discover_install, {
            "provider": "capability",
            "id": "example",
        }
    response = await dashboard_refusal_layer()(_request(body), handler)
    assert response.status == 409 and json.loads(response.body)["code"] == "config_unreadable"
    assert install.await_count == (1 if when == "during-install" else 0)


def test_onboarding_reports_the_item_whose_registry_is_unreadable(files, monkeypatch):
    from onboarding_import_helpers import _select

    from kiro_crew import onboarding_import

    home = Path.home()
    source = home / ".codex"
    source.mkdir()
    (source / "config.toml").write_text(
        '[mcp_servers.helper]\ncommand = "helper"\n', encoding="utf-8"
    )
    shared = home / ".kiro" / "settings" / "mcp.json"
    shared.parent.mkdir(parents=True, exist_ok=True)
    shared.write_bytes(b"\0unfinished")
    monkeypatch.setattr(mcp_file_save, "time", SimpleNamespace(sleep=lambda _: None))
    plan = _select(
        onboarding_import.preview_import(["codex"], home=home, env={}), ("codex", "mcp_servers")
    )
    result = onboarding_import.apply_import(plan, data_home=files[0].parent)
    assert result["imported"]["mcp_servers"] == 0
    assert {"source_id": "codex", "category_id": "mcp_servers", "reason": "write_failed"} in result[
        "skipped"
    ]
    assert [item["outcome"] for item in result["item_outcomes"]] == ["rejected"]
    assert files[0].read_bytes() == _text(BEFORE)


def test_write_open_retries_transient_contention(files, monkeypatch):
    path = files[0]
    inode = path.stat().st_ino
    opener = mcp_file_save._open
    calls = []

    def busy_once(target, **kwargs):
        calls.append(target)
        if len(calls) == 1:
            raise BlockingIOError(errno.EAGAIN, "temporarily busy")
        return opener(target, **kwargs)

    monkeypatch.setattr(mcp_file_save, "_open", busy_once)
    assert mcp_file_save.save_in_place(path, _text(AFTER))
    assert calls == [path, path]
    assert path.stat().st_ino == inode and path.read_bytes() == _text(AFTER)
