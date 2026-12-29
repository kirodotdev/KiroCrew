"""An install or update of an App leaves its source and its record agreeing.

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
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from apps_registry_helpers import _catalog_absent  # noqa: F401 - autouse fixture
from apps_registry_helpers import _explicit_registry_execution_admission  # noqa: F401
from apps_registry_helpers import _install_script_runs_on_this_host  # noqa: F401
from apps_registry_helpers import CommunicatedProc

from kiro_crew import atomic_write, platform_compat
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
        self._registering = False
        self.version = _OLD
        self.failing = ""
        self.row = {"name": "demo", "repo": _URL, "branch": "main", "resources": "app"}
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
                "description": "A demo",
            }
            if not self.managed:
                manifest["resources"] = "app"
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
            "get_registry_app": lambda _name: self.row,
            "_resolve_install_entry": lambda _name: (self.row, ""),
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
        real_data_dir = manager.app_data_dir

        def data_dir(name: str) -> Path:
            # The registration asks for it again right after its record is written.
            if self._registering and self.record().get("version") == self.version:
                self._registering = False
                if self.failing == "raises after the write":
                    raise RuntimeError("raised late")
            return real_data_dir(name)

        monkeypatch.setattr(manager, "app_data_dir", data_dir)

    @property
    def managed(self) -> bool:
        """Kiro Crew copies the App in, instead of running it from its checkout."""
        return self.row.get("resources") != "app"

    def manage(self) -> None:
        del self.row["resources"]

    @staticmethod
    def record() -> dict[str, Any]:
        path = manager.app_dir("demo") / "installed.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def _register(self, **kwargs: Any) -> AppResult:
        if self.failing == "refused":
            return AppResult(ok=False, name="demo", error="refused")
        if self.failing == "raises":
            raise OSError("raised")
        self._registering = True
        try:
            result = self._real_register(**kwargs)
        finally:
            self._registering = False
        if self.failing == "refused after the write":
            return replace(result, ok=False, error="refused late")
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


def _rewrite_manifest(folder: Any, **changes: Any) -> None:
    path = Path(folder) / "app.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**manifest, **changes}), encoding="utf-8")


@pytest.mark.parametrize("managed", [False, True], ids=["self-managed", "managed"])
@pytest.mark.parametrize("added_by", ["the build", "onInstall"])
def test_permissions_added_on_the_way_are_asked_before_anything_is_replaced(
    world: _World, monkeypatch: pytest.MonkeyPatch, managed: bool, added_by: str
) -> None:
    """The clone names nothing new. The question comes before a dependency is installed,
    before the app is taken down, and, for what a build adds, before ``onInstall`` runs.
    The no and the yes are both in the security log."""
    import kiro_crew.sel as sel_module
    from kiro_crew.apps import dependencies, update_ask

    if managed:
        world.manage()
    world.starting_home(True)
    steps: list[str] = []
    built, spawned = registry._run_app_build, registry.create_subprocess_limited
    setup = {"setup": {"onInstall": "true"}, "dependencies": {"commands": ["git"]}}

    async def build(folder: Path, *args: Any, **kwargs: Any) -> dict:
        more = {"permissions": {"cron": True}} if added_by == "the build" else {}
        _rewrite_manifest(folder, **setup, **more)
        return await built(folder, *args, **kwargs)

    async def spawn(*argv: Any, **kwargs: Any) -> Any:
        if "clone" not in argv:
            steps.append("onInstall")
            _rewrite_manifest(kwargs["cwd"], permissions={"cron": True})
        proc = await spawned(*argv, **kwargs)
        proc.pid = None  # A script that ended well has its group signalled; there is none.
        return proc

    async def resolve(*_args: Any, **_kwargs: Any) -> Any:
        steps.append("dependencies")
        return dependencies.DependencyResult()

    async def take_down() -> None:
        steps.append("taken down")

    log_class = type(sel_module.sel())
    write = log_class.log_api_access

    def record(self: Any, **row: Any) -> Any:
        if row.get("operation") == "update_permissions":
            steps.append(row["outcome"])
        return write(self, **row)

    # Patched on the class: a patch on the singleton instance is undone by setting
    # the bound method back on the instance, which then hides every later class
    # patch of this method for the rest of the worker.
    monkeypatch.setattr(log_class, "log_api_access", record)
    monkeypatch.setattr(registry, "_run_app_build", build)
    monkeypatch.setattr(registry, "create_subprocess_limited", spawn)
    monkeypatch.setattr(dependencies, "resolve_dependencies", resolve)
    install = registry.install_from_registry
    monkeypatch.setattr(
        registry, "install_from_registry", lambda name: install(name, before_replace=take_down)
    )

    with update_ask.asking(None):
        result, _waits = world.install()
    assert result is not None and result["code"] == update_ask.ASK_CODE, result
    assert result["added"] == {"permissions": {"cron": True}}
    assert steps == (["rejected"] if added_by == "the build" else ["onInstall", "rejected"])
    assert world.versions() == (_OLD, _OLD)

    steps.clear()
    with update_ask.asking(result["consent"]):
        result, _waits = world.install()
    assert result is not None and result["ok"], result
    down = ["taken down"] if managed else []
    assert steps == ["onInstall", "dependencies", *down, "allowed"]
    assert world.versions() == (_NEW, _NEW)


@pytest.mark.parametrize("added_by", ["the build", "onInstall", "the copy"])
def test_a_no_leaves_no_checkout_that_the_next_update_would_read(
    world: _World, monkeypatch: pytest.MonkeyPatch, added_by: str
) -> None:
    """The installed app has no checkout, so this update makes one. The next Update reads
    the checkout before it fetches, and would ask about the refused version for ever."""
    from kiro_crew.apps import update_ask

    world.manage()
    world.starting_home(True)
    shutil.rmtree(registry.app_source_dir("demo"))
    built, spawned = registry._run_app_build, registry.create_subprocess_limited
    more = {"permissions": {"cron": True}}

    async def build(folder: Path, *args: Any, **kwargs: Any) -> dict:
        _rewrite_manifest(folder, setup={"onInstall": "true"})
        if added_by == "the build":
            _rewrite_manifest(folder, **more)
        return await built(folder, *args, **kwargs)

    async def spawn(*argv: Any, **kwargs: Any) -> Any:
        if "clone" not in argv and added_by == "onInstall":
            _rewrite_manifest(kwargs["cwd"], **more)
        proc = await spawned(*argv, **kwargs)
        proc.pid = None
        return proc

    async def before_replace() -> None:
        if added_by == "the copy":
            _rewrite_manifest(registry.app_source_dir("demo"), **more)

    monkeypatch.setattr(registry, "_run_app_build", build)
    monkeypatch.setattr(registry, "create_subprocess_limited", spawn)
    install = registry.install_from_registry
    monkeypatch.setattr(
        registry,
        "install_from_registry",
        lambda name: install(name, before_replace=before_replace),
    )
    with update_ask.asking(None):
        result, _waits = world.install()
    assert result is not None and result["code"] == update_ask.ASK_CODE, result
    assert world.versions() == (None, _OLD)


def test_the_script_of_a_folder_the_build_switched_waits_for_the_yes(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row's folder is a link inside the checkout. The build points it at a release that
    adds a permission: that release is asked about, and its ``onInstall`` does not run."""
    from kiro_crew.apps import update_ask

    world.manage()
    world.starting_home(True)
    world.row["subdirectory"] = "current"
    built, spawned = registry._run_app_build, registry.create_subprocess_limited
    checked_out = registry._local_checkout
    ran: list[str] = []

    async def checkout(git: Any, url: str, branch: str, dest: Path, *args: Any) -> Any:
        answer = await checked_out(git, url, branch, dest, *args)
        for release in ("first", "second"):
            (dest / release).mkdir()
            shutil.copy(dest / "app.json", dest / release / "app.json")
        added = {"permissions": {"cron": True}, "setup": {"onInstall": "true"}}
        _rewrite_manifest(dest / "second", **added)
        platform_compat.symlink_or_junction(dest / "first", dest / "current")
        return answer

    async def build(folder: Path, *args: Any, **kwargs: Any) -> dict:
        root = registry.app_source_dir("demo")
        platform_compat.unlink_link_or_junction(root / "current")
        platform_compat.symlink_or_junction(root / "second", root / "current")
        return await built(folder, *args, **kwargs)

    async def spawn(*argv: Any, **kwargs: Any) -> Any:
        if "clone" not in argv:
            ran.append("onInstall")
        return await spawned(*argv, **kwargs)

    monkeypatch.setattr(registry, "_local_checkout", checkout)
    monkeypatch.setattr(registry, "_run_app_build", build)
    monkeypatch.setattr(registry, "create_subprocess_limited", spawn)
    with update_ask.asking(None):
        result, _waits = world.install()
    assert result is not None and result["code"] == update_ask.ASK_CODE, result
    assert (result["added"], ran) == ({"permissions": {"cron": True}}, [])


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


def _no_space(*_args: Any, **_kwargs: Any) -> None:
    raise OSError("no space left")


def test_a_cancel_held_by_the_registration_outlives_a_failed_step_after_it(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.starting_home(True)
    tasks: list[asyncio.Task] = []
    ran_in: list[threading.Thread] = []

    def register(**kwargs: Any) -> AppResult:
        ran_in.append(threading.current_thread())
        tasks[0].get_loop().call_soon_threadsafe(tasks[0].cancel)
        return world._register(**kwargs)

    monkeypatch.setattr(manager, "register_external_app", register)
    monkeypatch.setattr(manager, "refresh_app_config_keys", _no_space)

    async def main() -> None:
        tasks.append(asyncio.create_task(registry.install_from_registry("demo")))
        await asyncio.wait(tasks, timeout=_WAIT)
        assert tasks[0].cancelled()

    asyncio.run(main())
    assert ran_in and threading.current_thread() not in ran_in
    assert world.versions() == (_NEW, _NEW)


def test_a_late_refusal_is_the_error_shown_when_the_step_after_it_fails_too(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.starting_home(True)
    world.failing = "refused after the write"
    monkeypatch.setattr(manager, "refresh_app_config_keys", _no_space)
    result, _waits = world.install()

    assert result is not None and result["error"] == "refused late"
    assert world.versions() == (_NEW, _NEW)


@pytest.mark.parametrize("installed", [False, True], ids=["install", "update"])
@pytest.mark.parametrize("failing", ["refused after the write", "raises after the write"])
def test_a_late_failure_keeps_the_new_version_when_its_record_cannot_be_read_back(
    world: _World, monkeypatch: pytest.MonkeyPatch, installed: bool, failing: str
) -> None:
    """The registration says that its record is written; nothing has to read it to know."""
    world.starting_home(installed)
    world.failing = failing
    record = manager.app_dir("demo") / "installed.json"
    real_stat, real_register = os.stat, manager.register_external_app

    def unreadable(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if path == record:
            raise PermissionError("not now")
        return real_stat(path, *args, **kwargs)

    def register(**kwargs: Any) -> AppResult:
        try:
            return real_register(**kwargs)
        finally:
            monkeypatch.setattr(os, "stat", unreadable)

    monkeypatch.setattr(manager, "register_external_app", register)
    result, _waits = world.install()
    monkeypatch.setattr(os, "stat", real_stat)

    assert result is not None and not result["ok"]
    assert "late" in result["error"]
    assert result["version_landed"] is True
    assert world.versions() == (_NEW, _NEW)


@pytest.mark.parametrize("failing", list(_ENDS), ids=lambda f: f.replace(" ", "-") or "nothing")
def test_the_result_says_when_the_new_version_landed_though_it_failed(
    world: _World, failing: str
) -> None:
    world.starting_home(True)
    world.failing = failing
    result, _waits = world.install()

    assert result is not None
    assert result.get("version_landed", False) is failing.endswith("after the write")


@pytest.mark.parametrize("managed", [False, True], ids=["self-managed", "managed"])
@pytest.mark.parametrize("installed", [False, True], ids=["install", "update"])
def test_the_write_that_names_the_version_names_where_it_came_from(
    world: _World, monkeypatch: pytest.MonkeyPatch, installed: bool, managed: bool
) -> None:
    """One write: there is no moment, and no failure, that leaves only half of it."""
    if managed:
        world.manage()
    world.starting_home(installed)
    first_seen: list[dict[str, Any]] = []
    real_write = manager.atomic_write

    def write(path: Path, *args: Any, **kwargs: Any) -> None:
        real_write(path, *args, **kwargs)
        if Path(path).name == "installed.json" and world.record().get("version") == _NEW:
            first_seen.append(world.record())

    monkeypatch.setattr(manager, "atomic_write", write)
    result, _waits = world.install()

    assert result is not None and result["ok"], result
    seen = first_seen[0]
    assert (seen["source"], seen["sourceUrl"], seen["sourceCommit"]) == (
        "registry:demo",
        _URL,
        _COMMITS[_NEW],
    )


def test_a_managed_app_cancelled_while_it_is_copied_ends_on_one_version(world: _World) -> None:
    """The copy cannot be stopped, so the cancel waits for it, wherever it lands."""
    world.manage()
    start = world.starting_home(True)
    world.home(start)
    result, waits = world.install()
    assert result is not None and result["ok"], result
    assert world.versions() == (_NEW, _NEW)

    apart = []
    for at in range(waits):
        for cancel_at in ((at,), (at, at + 1)):
            world.home(start)
            world.install(*cancel_at)
            source, record = world.versions()
            if source != record:
                apart.append((cancel_at, (source, record)))
    assert not apart, "(cancelled at, (source, record))"


class _OnWindows:
    """``platform_compat`` as Windows answers it, for the renames that retry there."""

    IS_WINDOWS = True

    def __getattr__(self, name: str) -> Any:
        return getattr(platform_compat, name)


@pytest.mark.parametrize("managed", [True, False], ids=["managed", "self-managed"])
def test_a_cancelled_update_puts_the_old_checkout_back_past_a_handle_still_open(
    world: _World, monkeypatch: pytest.MonkeyPatch, managed: bool
) -> None:
    """Windows refuses to rename a folder while a file in it is open, as it is when a
    cancel lands while a worker still reads the new clone. The refusal passes once the
    worker ends, so a restore that retries puts the old checkout back."""
    if managed:
        world.manage()
    start = world.starting_home(True)
    world.home(start)
    _result, waits = world.install()
    monkeypatch.setattr(atomic_write, "platform_compat", _OnWindows())
    real_rename = os.rename
    refused: list[str] = []

    def rename(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if Path(src) == registry.app_source_dir("demo") and ".partial-" in Path(dst).name:
            if not refused or refused[-1] != str(dst):
                refused.append(str(dst))
                raise PermissionError(13, "The process cannot access the file", str(src))
        real_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", rename)

    apart = []
    for at in range(waits):
        world.home(start)
        world.install(at)
        source, record = world.versions()
        if source != record:
            apart.append((at, (source, record)))
    assert refused
    assert not apart, "(cancelled at, (source, record))"


def test_a_cancel_held_while_a_failed_build_is_undone_is_passed_on(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps.registry_pipeline import install_clone

    world.starting_home(True)
    tasks: list[asyncio.Task] = []
    real_restore = install_clone._restore_moved_aside

    async def build(*_args: Any, **_kwargs: Any) -> dict:
        await asyncio.sleep(0)
        raise OSError("build raised")

    def restore(*args: Any, **kwargs: Any) -> None:
        tasks[0].get_loop().call_soon_threadsafe(tasks[0].cancel)
        real_restore(*args, **kwargs)

    monkeypatch.setattr(registry, "_run_app_build", build)
    monkeypatch.setattr(install_clone, "_restore_moved_aside", restore)

    async def main() -> None:
        tasks.append(asyncio.create_task(registry.install_from_registry("demo")))
        await asyncio.wait(tasks, timeout=_WAIT)
        assert tasks[0].done()

    asyncio.run(main())
    assert tasks[0].cancelled()
    assert world.versions() == (_OLD, _OLD)


@pytest.mark.parametrize("cancelled", [False, True], ids=["fails", "cancelled"])
@pytest.mark.parametrize("installed", [False, True], ids=["install", "update"])
def test_a_managed_app_that_fails_after_its_record_keeps_the_new_version(
    world: _World, monkeypatch: pytest.MonkeyPatch, installed: bool, cancelled: bool
) -> None:
    world.manage()
    world.starting_home(installed)
    tasks: list[asyncio.Task] = []

    def late() -> None:
        assert world.record()["version"] == _NEW
        if cancelled:
            tasks[0].get_loop().call_soon_threadsafe(tasks[0].cancel)
        raise OSError("no space left")

    monkeypatch.setattr(manager, "refresh_app_config_keys", late)

    async def main() -> None:
        tasks.append(asyncio.create_task(registry.install_from_registry("demo")))
        await asyncio.wait(tasks, timeout=_WAIT)
        assert tasks[0].done()

    asyncio.run(main())
    assert world.versions() == (_NEW, _NEW)
    assert tasks[0].cancelled() is cancelled
    if not cancelled:
        result = tasks[0].result()
        assert not result["ok"] and "no space left" in result["error"]
        assert result["version_landed"] is True


@pytest.mark.parametrize("installed", [False, True], ids=["install", "update"])
def test_a_managed_app_whose_record_was_put_back_did_not_land(
    world: _World, monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    from kiro_crew.apps import hidden_sessions

    world.manage()
    world.starting_home(installed)
    failed: list[bool] = []

    def once_written() -> None:
        # The last step of the record's own write.
        if world.record().get("version") == _NEW and not failed:
            failed.append(True)
            raise OSError("no space left")

    monkeypatch.setattr(hidden_sessions, "request_hiding_refresh", once_written)
    result, _waits = world.install()

    assert failed and result is not None and not result["ok"]
    assert "version_landed" not in result
    assert world.versions()[1] == (_OLD if installed else None)
    if installed:
        # The old files are back too, not only the record.
        manifest = json.loads((manager.app_dir("demo") / "app.json").read_text(encoding="utf-8"))
        assert manifest["version"] == _OLD


def test_a_managed_update_whose_old_files_cannot_come_back_does_not_claim_its_record(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new record left with the new files before the put-back failed."""
    from kiro_crew.apps import hidden_sessions

    world.manage()
    world.starting_home(True)
    renames: list[bool] = []
    real_rename = manager._rename_pinned

    def late() -> None:
        if world.record().get("version") == _NEW:
            raise OSError("no space left")

    def rename(*args: Any) -> None:
        renames.append(True)
        if len(renames) == 2:  # the first retired the old files, this one takes them back
            raise OSError("in use")
        real_rename(*args)

    monkeypatch.setattr(hidden_sessions, "request_hiding_refresh", late)
    monkeypatch.setattr(manager, "_rename_pinned", rename)
    result, _waits = world.install()

    assert result is not None and "rollback failed: in use" in result["error"]
    assert world.record() == {}
    assert "version_landed" not in result


@pytest.mark.parametrize("installed", [False, True], ids=["install", "update"])
def test_a_cancelled_managed_copy_is_not_passed_on_before_it_ends(
    world: _World, monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    """The caller stops the turns of an ended grant once the cancel reaches it."""
    world.manage()
    world.starting_home(installed)
    release = threading.Event()
    step = "update_app" if installed else "install_app"
    real_copy = getattr(registry, step)

    async def main() -> None:
        loop, entered = asyncio.get_running_loop(), asyncio.Event()

        def copy(*args: Any, **kwargs: Any) -> AppResult:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(_WAIT)
            return real_copy(*args, **kwargs)

        monkeypatch.setattr(registry, step, copy)
        task = asyncio.create_task(registry.install_from_registry("demo"))
        arrived = asyncio.create_task(entered.wait())
        try:
            await asyncio.wait({task, arrived}, timeout=_WAIT, return_when="FIRST_COMPLETED")
            assert entered.is_set() and not task.done()
            for _ in range(2):
                task.cancel()
                # The cancel reaches the install, which has every chance to end on it.
                for _ in range(5):
                    await asyncio.sleep(0)
                assert not task.done()
        finally:
            arrived.cancel()
            release.set()
        await asyncio.wait({task}, timeout=_WAIT)
        assert task.cancelled()
        assert world.versions() == (_NEW, _NEW)

    asyncio.run(main())


@pytest.mark.parametrize("managed", [False, True], ids=["self-managed", "managed"])
def test_a_held_cancel_still_puts_back_a_checkout_updated_in_place(
    world: _World, monkeypatch: pytest.MonkeyPatch, managed: bool
) -> None:
    """No moved-aside checkout holds the old source then, so only the rollback can."""
    if managed:
        world.manage()
    world.starting_home(True)
    tasks: list[asyncio.Task] = []
    rolled_back: list[str] = []
    real_build = registry._clone_build_app

    async def pulled(*args: Any, **kwargs: Any) -> dict:
        return {**await real_build(*args, **kwargs), "_checkout_preexisted": True}

    async def roll_back(name: str, *_args: Any, **_kwargs: Any) -> None:
        await asyncio.sleep(0)
        rolled_back.append(name)

    def refused(*_args: Any, **_kwargs: Any) -> AppResult:
        tasks[0].get_loop().call_soon_threadsafe(tasks[0].cancel)
        return AppResult(ok=False, name="demo", error="refused")

    monkeypatch.setattr(registry, "_clone_build_app", pulled)
    monkeypatch.setattr(registry, "_roll_back_post_script_refusal", roll_back)
    if managed:
        monkeypatch.setattr(registry, "update_app", refused)
    else:
        monkeypatch.setattr(manager, "register_external_app", refused)

    async def main() -> None:
        tasks.append(asyncio.create_task(registry.install_from_registry("demo")))
        await asyncio.wait(tasks, timeout=_WAIT)
        assert tasks[0].cancelled()

    asyncio.run(main())
    assert rolled_back == ["demo"]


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


def test_a_record_that_is_not_a_file_is_refused_without_being_opened(world: _World) -> None:
    """Opening a FIFO waits for a writer, and a cancel would wait for that."""
    world.home()
    record = manager.app_dir("demo") / "installed.json"
    record.parent.mkdir(parents=True)
    if hasattr(os, "mkfifo"):
        os.mkfifo(record)
    else:
        record.mkdir()
    result, _waits = world.install()

    assert result is not None and "is not a regular file" in result["error"]


def test_a_registration_that_was_rolled_back_puts_the_old_source_back(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its record was written and put back, so the bytes can differ from the old ones."""
    world.starting_home(True)
    record = manager.app_dir("demo") / "installed.json"
    ran_in: list[threading.Thread] = []

    def register(**_kwargs: Any) -> AppResult:
        ran_in.append(threading.current_thread())
        record.write_text(json.dumps(world.record(), indent=7), encoding="utf-8")
        return AppResult(ok=False, name="demo", error="rolled back")

    monkeypatch.setattr(manager, "register_external_app", register)
    world.install()

    assert ran_in and threading.current_thread() not in ran_in
    assert world.versions() == (_OLD, _OLD)
