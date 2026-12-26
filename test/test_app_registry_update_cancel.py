"""An install or update of a self-managed App leaves its source and its record agreeing.

A self-managed App runs from its checkout under ``app-sources``, and ``installed.json``
names the version Kiro Crew granted. An update that is refused, fails or is cancelled
must leave both on one version. These tests drive the real ``install_from_registry``,
the real registration and the real renames, with only git and the build replaced. They
end each scenario at every point where the install waits, once with one cancel and once
with a second cancel at the next wait.

A gateway process killed in the middle gives no such guarantee, so no test claims it.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest
from apps_registry_helpers import _catalog_absent  # noqa: F401 - autouse fixture
from apps_registry_helpers import _explicit_registry_execution_admission  # noqa: F401
from apps_registry_helpers import _install_script_runs_on_this_host  # noqa: F401
from apps_registry_helpers import CommunicatedProc

from kiro_crew.apps import manager, registry
from kiro_crew.apps.manager import AppResult
from kiro_crew.testing.ids import UNALLOCATABLE_PID

_URL = "https://example.com/demo.git"
_OLD, _NEW = "1.0.0", "1.1.0"
_COMMITS = {_OLD: "a" * 40, _NEW: "b" * 40}
_WAIT = 30.0

Versions = tuple[str | None, str | None]


class _CancelledAt:
    """Awaits *coro* and cancels the task at the waits numbered in *cancel_at*."""

    def __init__(self, coro: Coroutine[Any, Any, dict], cancel_at: tuple[int, ...]) -> None:
        self._coro, self._cancel_at = coro, cancel_at
        self.waits = 0

    def __await__(self):
        inner = self._coro.__await__()
        task = asyncio.current_task()
        assert task is not None
        resume: Callable[[Any], Any] = inner.send
        value: Any = None
        while True:
            try:
                waiting_on = resume(value)
            except StopIteration as stop:
                return stop.value
            if self.waits in self._cancel_at:
                asyncio.get_running_loop().call_soon(task.cancel)
            self.waits += 1
            try:
                value = yield waiting_on
                resume = inner.send
            except BaseException as exc:  # noqa: BLE001 - handed to the install as it is
                resume, value = inner.throw, exc


class _Proc(CommunicatedProc):
    pid = UNALLOCATABLE_PID

    def __init__(self, returncode: int) -> None:
        self.returncode = returncode

    async def communicate(self, *_args: Any, **_kwargs: Any) -> tuple[bytes, bytes]:
        await asyncio.sleep(0)
        return b"out", b""


class _World:
    """One App in a registry, and the data homes its installs run in."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._monkeypatch, self._tmp_path = monkeypatch, tmp_path
        self._homes = 0
        self.version = _OLD
        self.failing = ""
        row = {"name": "demo", "repo": _URL, "branch": "main", "resources": "app"}
        real_build = registry._run_app_build

        async def nothing(*_args: Any, **_kwargs: Any) -> None:
            await asyncio.sleep(0)

        async def origin(_dest: Path) -> str:
            return _URL

        async def unwrapped(argv: list[str], **_kwargs: Any) -> tuple[list[str], None]:
            return list(argv), None

        async def same_env(env: dict[str, str], *_args: Any, **_kwargs: Any) -> dict[str, str]:
            return dict(env)

        async def spawn(*argv: Any, **_kwargs: Any) -> _Proc:
            if "clone" in argv:
                git_dir = Path(argv[-1]) / ".git"
                git_dir.mkdir(parents=True, exist_ok=True)
                (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
                return _Proc(128 if self.failing == "clone" else 0)
            return _Proc(1 if self.failing == "script" else 0)

        async def checkout(_git: Any, _url: str, _branch: str, dest: Path, *_args: Any):
            await asyncio.sleep(0)
            manifest: dict[str, Any] = {
                "name": "demo",
                "version": self.version,
                "displayName": "Demo",
                "resources": "app",
            }
            if self.failing == "script":
                manifest["setup"] = {"onInstall": "false"}
            (dest / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
            return 0, ""

        async def build(*args: Any, **kwargs: Any) -> dict:
            if self.failing == "build":
                await asyncio.sleep(0)
                return {"ok": False, "name": "demo", "error": "build failed"}
            return await real_build(*args, **kwargs)

        for name, double in {
            "get_registry_app": lambda _name: row,
            "_resolve_install_entry": lambda _name: (row, ""),
            "_entry_git_url": lambda _entry: _URL,
            # No git on the host is needed: every spawn is the double below.
            "git_unavailable_refusal": lambda _name: None,
            "_trusted_git": lambda: "git",
            "is_clone_host_trusted": lambda _url: True,
            "cgroup_scope_argv": lambda argv: argv,
            "_clone_origin_url": origin,
            "_fetch_app_manifest": nothing,
            "_kill_process_group": nothing,
            "wrap_argv_async": unwrapped,
            "_transfer_env": same_env,
            "create_subprocess_limited": spawn,
            "_local_checkout": checkout,
            "_run_app_build": build,
            "_resolved_clone_commit": lambda _root: _COMMITS[self.version],
        }.items():
            monkeypatch.setattr(registry, name, double)
        self._real_register = manager.register_external_app
        monkeypatch.setattr(manager, "register_external_app", self._register)

    def _register(self, **kwargs: Any) -> AppResult:
        if self.failing == "refused":
            return AppResult(ok=False, name="demo", error="refused")
        if self.failing == "raises":
            raise OSError("raised")
        result = self._real_register(**kwargs)
        if self.failing == "refused after the write":
            return AppResult(ok=False, name="demo", error="refused late")
        if self.failing == "raises after the write":
            raise OSError("raised late")
        return result

    def home(self, copy_of: Path | None = None) -> Path:
        self._homes += 1
        home = self._tmp_path / f"home-{self._homes}"
        if copy_of is None:
            home.mkdir()
        else:
            shutil.copytree(copy_of, home, symlinks=True)
        self._monkeypatch.setenv("KIROCREW_HOME", str(home))
        return home

    def starting_home(self, installed: bool) -> Path:
        """A home with version 1.0.0 *installed*, or none; the next clone is 1.1.0."""
        home = self.home()
        if installed:
            result, _waits = self.install()
            assert result is not None and result["ok"], result
            assert self.versions() == (_OLD, _OLD)
        self.version = _NEW
        return home

    def install(self, *cancel_at: int) -> tuple[dict | None, int]:
        """One install or update; its result (``None``: cancelled) and how often it waited."""

        async def main() -> tuple[dict | None, int]:
            stepped = _CancelledAt(registry.install_from_registry("demo"), cancel_at)

            async def run() -> dict:
                return await stepped

            task = asyncio.create_task(run())
            await asyncio.wait({task}, timeout=_WAIT)
            assert task.done()
            return (None if task.cancelled() else task.result()), stepped.waits

        return asyncio.run(main())

    @staticmethod
    def versions() -> Versions:
        """The version of the source, and the version of the record."""

        def version(path: Path) -> str | None:
            try:
                return json.loads(path.read_text(encoding="utf-8"))["version"]
            except FileNotFoundError:
                return None

        return (
            version(registry.app_source_dir("demo") / "app.json"),
            version(manager.app_dir("demo") / "installed.json"),
        )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _World:
    return _World(monkeypatch, tmp_path)


#: What fails, and the versions a first install and an update end on when nothing is
#: cancelled. A first install that fails after its clone keeps the clone with no record.
_ENDS: dict[str, tuple[Versions, Versions]] = {
    "": ((_NEW, _NEW), (_NEW, _NEW)),
    "clone": ((None, None), (_OLD, _OLD)),
    "build": ((_NEW, None), (_OLD, _OLD)),
    "script": ((_NEW, None), (_OLD, _OLD)),
    "refused": ((_NEW, None), (_OLD, _OLD)),
    "raises": ((_NEW, None), (_OLD, _OLD)),
    "refused after the write": ((_NEW, _NEW), (_NEW, _NEW)),
    "raises after the write": ((_NEW, _NEW), (_NEW, _NEW)),
}


@pytest.mark.parametrize("failing", _ENDS, ids=lambda f: f.replace(" ", "-") or "nothing")
def test_source_and_record_agree_wherever_it_is_cancelled(world: _World, failing: str) -> None:
    apart = []
    for installed, expected in zip((False, True), _ENDS[failing], strict=True):
        world.version, world.failing = _OLD, ""
        start = world.starting_home(installed)
        world.failing = failing

        world.home(start)
        result, waits = world.install()
        assert result is not None and result["ok"] is (failing == "")
        if world.versions() != expected:
            apart.append((installed, (), world.versions()))

        for at in range(waits):
            for cancel_at in ((at,), (at, at + 1)):
                world.home(start)
                world.install(*cancel_at)
                source, record = world.versions()
                # Before the first record there is only the clone, or nothing.
                if source != record and (installed or record is not None):
                    apart.append((installed, cancel_at, (source, record)))
    assert not apart, "(was installed, cancelled at, (source, record))"


@pytest.mark.parametrize("failing", ["", "refused"], ids=["written", "refused"])
def test_a_cancelled_update_waits_for_its_registration(
    world: _World, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """It runs off the loop, and nothing is cleaned up or passed on before it ends."""
    world.starting_home(True)
    world.failing = failing
    release = threading.Event()
    refreshed: list[bool] = []
    monkeypatch.setattr(manager, "refresh_app_config_keys", lambda: refreshed.append(True))

    async def main() -> None:
        loop, entered = asyncio.get_running_loop(), asyncio.Event()
        on_loop = threading.get_ident()

        def register(**kwargs: Any) -> AppResult:
            assert threading.get_ident() != on_loop
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(_WAIT)
            return world._register(**kwargs)

        monkeypatch.setattr(manager, "register_external_app", register)
        task = asyncio.create_task(registry.install_from_registry("demo"))
        arrived = asyncio.create_task(entered.wait())
        try:
            await asyncio.wait({task, arrived}, timeout=_WAIT, return_when="FIRST_COMPLETED")
            assert entered.is_set() and not task.done()
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
                assert not task.done()
                assert world.versions() == (_NEW, _OLD)
        finally:
            arrived.cancel()
            release.set()
        await asyncio.wait({task}, timeout=_WAIT)
        assert task.cancelled()

    asyncio.run(main())
    ends_on = _OLD if failing else _NEW
    assert world.versions() == (ends_on, ends_on)
    record = json.loads((manager.app_dir("demo") / "installed.json").read_text(encoding="utf-8"))
    assert record["sourceCommit"] == _COMMITS[ends_on]
    assert refreshed == ([] if failing else [True])


def test_a_cancel_held_by_the_registration_outlives_a_failed_provenance_write(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.starting_home(True)
    tasks: list[asyncio.Task] = []
    ran_in: list[threading.Thread] = []

    def register(**kwargs: Any) -> AppResult:
        ran_in.append(threading.current_thread())
        tasks[0].get_loop().call_soon_threadsafe(tasks[0].cancel)
        return world._register(**kwargs)

    def no_space(*_args: Any, **_kwargs: Any) -> bool:
        raise OSError("no space left")

    monkeypatch.setattr(manager, "register_external_app", register)
    monkeypatch.setattr(registry, "set_app_provenance", no_space)

    async def main() -> None:
        tasks.append(asyncio.create_task(registry.install_from_registry("demo")))
        await asyncio.wait(tasks, timeout=_WAIT)
        assert tasks[0].cancelled()

    asyncio.run(main())
    assert ran_in and threading.current_thread() not in ran_in
    assert world.versions() == (_NEW, _NEW)


def test_a_late_refusal_is_the_error_shown_when_its_provenance_write_fails_too(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.starting_home(True)
    world.failing = "refused after the write"

    def no_space(*_args: Any, **_kwargs: Any) -> bool:
        raise OSError("no space left")

    monkeypatch.setattr(registry, "set_app_provenance", no_space)
    result, _waits = world.install()

    assert result is not None and result["error"] == "refused late"
    assert world.versions() == (_NEW, _NEW)


@pytest.mark.parametrize("empty_folder", [False, True])
def test_a_failed_update_with_no_checkout_to_put_back_leaves_no_new_source(
    world: _World, monkeypatch: pytest.MonkeyPatch, empty_folder: bool
) -> None:
    ran_in: list[threading.Thread] = []
    real_set_aside = registry._set_aside_unrecorded_clone

    def set_aside_new_clone(*args: Any) -> None:
        ran_in.append(threading.current_thread())
        real_set_aside(*args)

    monkeypatch.setattr(registry, "_set_aside_unrecorded_clone", set_aside_new_clone)
    world.starting_home(True)
    shutil.rmtree(registry.app_source_dir("demo"))
    if empty_folder:
        registry.app_source_dir("demo").mkdir()
    world.failing = "refused"

    result, _waits = world.install()

    assert result is not None and not result["ok"]
    assert world.versions() == (None, _OLD)
    set_aside = list(registry.app_source_dir("demo").parent.glob("demo.partial-*"))
    assert [
        json.loads((d / "app.json").read_text(encoding="utf-8"))["version"] for d in set_aside
    ] == [_NEW]
    assert len(ran_in) == 1 and threading.current_thread() not in ran_in


def test_a_checkout_put_back_stays_when_the_first_look_at_it_failed(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A look that fails says nothing about what stood there, so nothing is set aside."""
    world.starting_home(True)
    world.failing = "refused"
    slot = registry.app_source_dir("demo")
    real_stat, real_identity = os.stat, registry._slot_identity
    looks: list[Path] = []

    def unreadable(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if path == slot:
            raise PermissionError("not now")
        return real_stat(path, *args, **kwargs)

    def first_look_fails(path: Path) -> Any:
        looks.append(path)
        if len(looks) > 1:
            return real_identity(path)
        with monkeypatch.context() as patched:
            patched.setattr(os, "stat", unreadable)
            return real_identity(path)

    monkeypatch.setattr(registry, "_slot_identity", first_look_fails)
    result, _waits = world.install()

    assert result is not None and not result["ok"]
    assert len(looks) == 2
    assert world.versions() == (_OLD, _OLD)


def test_a_record_that_is_not_a_file_is_refused_without_being_opened(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening a FIFO waits for a writer, and a cancel would wait for that."""
    world.home()
    record = manager.app_dir("demo") / "installed.json"
    record.parent.mkdir(parents=True)
    if hasattr(os, "mkfifo"):
        os.mkfifo(record)
    else:
        record.mkdir()
    opened: list[Path] = []

    def read(path: Path) -> bytes:
        opened.append(path)
        raise OSError("opened")

    monkeypatch.setattr(registry, "read_bytes_with_retry", read)
    result, _waits = world.install()

    assert result is not None and "is not a regular file" in result["error"]
    assert not opened


def test_a_change_made_while_the_registration_waits_is_not_taken_for_its_own(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer that lets the record lock go must not make a refusal look written."""
    world.starting_home(True)
    world.failing = "refused"
    record = manager.app_dir("demo") / "installed.json"
    real_lock = registry.app_record_lock

    def after_another_writer(name: str, **kwargs: Any):
        record.write_text(record.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        return real_lock(name, **kwargs)

    monkeypatch.setattr(registry, "app_record_lock", after_another_writer)
    world.install()

    assert world.versions() == (_OLD, _OLD)


def test_a_rolled_back_record_written_with_other_bytes_is_not_taken_for_the_new_one(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.starting_home(True)
    record = manager.app_dir("demo") / "installed.json"
    ran_in: list[threading.Thread] = []

    def register(**_kwargs: Any) -> AppResult:
        ran_in.append(threading.current_thread())
        record.write_text(
            json.dumps(json.loads(record.read_text(encoding="utf-8")), indent=7), encoding="utf-8"
        )
        return AppResult(ok=False, name="demo", error="rolled back")

    monkeypatch.setattr(manager, "register_external_app", register)
    world.install()

    assert ran_in and threading.current_thread() not in ran_in
    assert world.versions() == (_OLD, _OLD)
