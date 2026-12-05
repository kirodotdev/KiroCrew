"""A blob clone that times out or is cancelled ends with its transport helper.

``/api/apps/blob`` clones a registry app's repo (App Store icons and screenshots)
while it holds a slot of ``_BLOB_FETCH_SEMAPHORE``. ``git clone`` runs its
transport (``git remote-http``, ``ssh``) as a child that inherits git's pipes, and
a stalled connection is why a clone times out in the first place. If only ``git``
is killed, the helper keeps the pipes open, the reap waits on it, and the slot
stays taken; once every slot is held so, later icons stay blank.

The stand-in clone is :data:`LONG_CHILD_WITH_GRANDCHILD`: a child that starts a
long-lived grandchild holding the inherited pipes. The timeout is forced only once
both pids are on disk, so the outcome never depends on how fast the runner is.
Each test kills a fresh process tree, so the module runs on one worker and starts
one tree at a time.
"""

from __future__ import annotations

import asyncio
import socket
import sys
from pathlib import Path
from typing import Any

import pytest
from spawn_test_helpers import LONG_CHILD_WITH_GRANDCHILD, await_gone, await_pids, kill_leftovers

import kiro_crew.apps.registry as reg_mod
import kiro_crew.apps.routes as routes_mod
from conftest import requires_git
from kiro_crew import platform_compat
from kiro_crew.sandbox import create_subprocess_limited as real_spawn
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.xdist_group(name="blob_clone_timeout")

REPO = "https://github.com/example/CoolApp.git"


def _plain_clone_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Take the single-process clone branch with no sandbox wrapper or cgroup scope."""
    monkeypatch.setattr(reg_mod, "is_clone_host_trusted", lambda url: True)
    monkeypatch.setattr(routes_mod, "_proxy_env_has_credentials", lambda url: False)
    monkeypatch.setattr(routes_mod, "wrap_argv", lambda cmd, **kwargs: (cmd, None))
    monkeypatch.setattr(routes_mod, "cgroup_scope_argv", lambda cmd: cmd)


class _StalledClone:
    """Spawns the child/grandchild pair in place of the clone and records what it was given."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, time_out: bool) -> None:
        self._monkeypatch = monkeypatch
        self._pidfile = tmp_path / "pids"
        self._time_out = time_out
        self.spawn_kwargs: dict[str, Any] = {}
        self.pids: tuple[int, ...] = ()
        self.started = asyncio.Event()

    async def __call__(self, *_argv: str, **kwargs: Any) -> asyncio.subprocess.Process:
        self.spawn_kwargs = kwargs
        proc = await real_spawn(
            sys.executable, "-c", LONG_CHILD_WITH_GRANDCHILD, str(self._pidfile), **kwargs
        )
        try:
            self.pids = await asyncio.to_thread(await_pids, self._pidfile)
        except BaseException:
            # The clone never sees this process, so the stand-in ends it itself.
            await platform_compat.kill_and_reap(proc)
            raise
        if self._time_out:
            # The wait starts after the spawn returns, so it reads this value.
            self._monkeypatch.setattr(routes_mod, "_BLOB_FETCH_TIMEOUT", 0)
        self.started.set()
        return proc


async def _fetch(tmp_path: Path) -> bool:
    """What ``handle_blob_proxy`` does on a cache miss: take a slot, then clone."""
    async with routes_mod._BLOB_FETCH_SEMAPHORE:
        return await routes_mod._fetch_git_blob(
            REPO, "main", "icon.png", tmp_path / "icon.png", git_url=REPO
        )


@pytest.fixture
def slot(monkeypatch: pytest.MonkeyPatch) -> asyncio.Semaphore:
    """A single slot, so a clone that kept it would leave it locked."""
    sem = asyncio.Semaphore(1)
    monkeypatch.setattr(routes_mod, "_BLOB_FETCH_SEMAPHORE", sem)
    return sem


async def _assert_all_gone(pids: tuple[int, ...]) -> None:
    survivors = await asyncio.to_thread(lambda: [pid for pid in pids if not await_gone(pid)])
    assert not survivors, f"clone processes still running after the clone ended: {survivors}"


@pytest.mark.asyncio
async def test_timed_out_clone_ends_with_its_helper_and_frees_its_slot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, slot: asyncio.Semaphore
) -> None:
    _plain_clone_path(monkeypatch)
    clone = _StalledClone(monkeypatch, tmp_path, time_out=True)
    monkeypatch.setattr(routes_mod, "create_subprocess_limited", clone)
    try:
        result = await finished(_fetch(tmp_path), "the timed-out clone giving its slot back")
        assert result is False
        assert not slot.locked(), "a timed-out clone kept its blob-fetch slot"
        await _assert_all_gone(clone.pids)
        assert clone.spawn_kwargs.get("start_new_session") == platform_compat.IS_POSIX
        assert clone.spawn_kwargs.get("creationflags") == platform_compat.CREATE_NEW_PROCESS_GROUP
    finally:
        kill_leftovers(clone.pids)


@pytest.mark.asyncio
async def test_cancelled_clone_ends_with_its_helper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, slot: asyncio.Semaphore
) -> None:
    _plain_clone_path(monkeypatch)
    clone = _StalledClone(monkeypatch, tmp_path, time_out=False)
    monkeypatch.setattr(routes_mod, "create_subprocess_limited", clone)
    task = asyncio.ensure_future(_fetch(tmp_path))
    try:
        await finished(clone.started.wait(), "the clone and its helper starting")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await finished(task, "the cancelled clone unwinding")
        assert not slot.locked()
        await _assert_all_gone(clone.pids)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        kill_leftovers(clone.pids)


@requires_git
@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX transport-helper layout; the stand-in tests cover the Windows tree kill",
)
@pytest.mark.asyncio
async def test_real_git_clone_of_a_server_that_never_answers_gives_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Real git against a listener that never answers, so its transport helper holds the pipes."""
    _plain_clone_path(monkeypatch)
    monkeypatch.setattr(routes_mod, "_BLOB_FETCH_TIMEOUT", 1)
    # The kernel completes each connection in the backlog; nobody reads or answers.
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(8)
        url = f"http://127.0.0.1:{silent.getsockname()[1]}/x.git"

        async def spawn_real_git(*_argv: str, **kwargs: Any) -> asyncio.subprocess.Process:
            return await real_spawn(
                "git", "clone", "--depth", "1", url, str(tmp_path / "clone"), **kwargs
            )

        monkeypatch.setattr(routes_mod, "create_subprocess_limited", spawn_real_git)
        result = await finished(
            routes_mod._fetch_git_blob(
                REPO, "main", "icon.png", tmp_path / "icon.png", git_url=REPO
            ),
            "a real git clone of a silent server giving up",
        )
    assert result is False
