"""A busy engine process that a launch now would sign in otherwise takes no new work."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from test_update_provider import _UNALLOCATABLE_PID

from kiro_crew.agent_sdk import engine_sign_in as esi
from kiro_crew.config import KiroCrewConfig
from kiro_crew.kiro_prerequisite_identity import _combine_identity_fingerprints as fp
from kiro_crew.session import SessionManager
from kiro_crew.session_lifecycle_parts import identity_retirement
from kiro_crew.testing.wait import await_until

_KEY = esi.api_key_identity("key-a")
_ON_KEY = fp("cli", "", "digest-a")
_ON_VAULT = fp("cli", "vault", "digest-a")


def _runtime(stamp: str, *, host_auth: bool | None, key: str = "", overlay: bool = False):
    """A busy process; ``host_auth=None`` is one off Crew's engine bundle, handed the key."""
    killed: list[str] = []

    async def kill(*, expected: bool = False, reason: str = "") -> None:
        killed.append(reason)

    runtime = SimpleNamespace(
        uses_kiro_identity_store=True,
        spawn_identity=stamp,
        has_active_or_initializing_sessions=lambda: True,
        kill=kill,
        killed=killed,
        is_alive=lambda: not killed,
        pid=_UNALLOCATABLE_PID,
        _extra_env={"KIRO_API_KEY": "own"} if overlay else None,
    )
    if host_auth is not None:
        runtime._kas_engine_bundle = True
        runtime._kas_host_auth = host_auth
        runtime._harness_resolved = SimpleNamespace(spawn_api_key_identity=key)
    return runtime


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stamp", "host_auth", "key", "now", "live", "moved"),
    [
        # Key removed in Settings: that route sweeps with no fingerprint.
        (_ON_KEY, False, _KEY, (False, "", False), "", True),
        # A stored sign-in added beside the key, which it now comes before.
        (_ON_KEY, False, _KEY, (False, _KEY, True), _ON_VAULT, True),
        # The stored sign-in removed, so the saved key signs in.
        (_ON_VAULT, True, "", (True, _KEY, False), _ON_KEY, True),
        # Signed out with no key.
        (_ON_VAULT, True, "", (False, "", False), "", True),
        # The key removed under a process that is handed it directly.
        (_ON_KEY, None, "", (False, "", False), "", True),
        # Nothing changed.
        (_ON_KEY, False, _KEY, (True, _KEY, False), "", False),
        (_ON_VAULT, True, "", (False, _KEY, True), "", False),
        (_ON_KEY, None, "", (True, _KEY, False), "", False),
    ],
    # Named: a key's digest is salted per process, so it cannot name a case across workers.
    ids=[
        "key-removed",
        "vault-added",
        "vault-removed",
        "signed-out",
        "cli-key-removed",
        "same-key",
        "same-vault",
        "cli-same-key",
    ],
)
async def test_the_sweep_parks_a_busy_process_a_launch_now_would_sign_in_otherwise(
    monkeypatch: pytest.MonkeyPatch,
    stamp: str,
    host_auth: bool | None,
    key: str,
    now: tuple[bool, str, bool],
    live: str,
    moved: bool,
) -> None:
    monkeypatch.setattr(esi, "read_launch_sign_in", lambda: esi.LaunchSignIn(*now))
    manager = SessionManager(KiroCrewConfig())
    bg = _runtime(stamp, host_auth=host_auth, key=key)
    task = _runtime(stamp, host_auth=host_auth, key=key)
    own_key = _runtime(stamp, host_auth=host_auth, key=key, overlay=True)
    manager._bg_runtime = bg  # type: ignore[assignment]
    manager._subagent_runtimes["taskrunner:t:runtime"] = task  # type: ignore[index]
    manager._subagent_runtimes["cron:own-key"] = own_key  # type: ignore[index]

    await manager.retire_kiro_identity_sessions(fingerprint=live, spare_children=bool(live))

    assert (manager._bg_runtime is None) is moved
    assert ("taskrunner:t:runtime" not in manager._subagent_runtimes) is moved
    assert (task in manager._draining_subagent_runtimes) is moved
    assert (bg in manager._draining_bg_runtimes) is moved
    assert manager._subagent_runtimes["cron:own-key"] is own_key
    # Work in flight is never stopped.
    assert bg.killed == task.killed == []


@pytest.mark.asyncio
async def test_a_moved_chat_process_takes_no_new_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(esi, "read_launch_sign_in", lambda: esi.LaunchSignIn(False, "", False))
    asked: list[object] = []
    monkeypatch.setattr(
        identity_retirement.RUNTIME_OWNERSHIP,
        "close_runtimes_to_joins",
        lambda match: asked.append(match),
    )
    manager = SessionManager(KiroCrewConfig())

    await manager.retire_kiro_identity_sessions(fingerprint="")

    assert asked[0](_runtime(_ON_KEY, host_auth=False, key=_KEY)) is True
    assert asked[0](_runtime("store", host_auth=True)) is False


@pytest.mark.asyncio
async def test_a_matching_stamp_does_not_spare_a_moved_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A key added with priority on: a Crew-owned engine's stamp still matches without it.
    monkeypatch.setattr(esi, "read_launch_sign_in", lambda: esi.LaunchSignIn(True, _KEY, True))
    live = fp("cli", "vault", "digest-a")
    manager = SessionManager(KiroCrewConfig())
    bg = _runtime(fp("cli", "vault"), host_auth=True)
    manager._bg_runtime = bg  # type: ignore[assignment]

    await manager.retire_kiro_identity_sessions(fingerprint=live, spare_children=True)

    assert manager._bg_runtime is None and bg.killed == []


def test_an_unreadable_env_file_is_not_a_removed_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KIRO_API_KEY", raising=False)

    def unreadable(name: str, *, definitive: list[bool] | None = None) -> str:
        if definitive is not None:
            definitive.append(False)
        return ""

    monkeypatch.setattr("kiro_crew.config.loader.read_env_file_credential", unreadable)

    with pytest.raises(OSError):
        esi.read_launch_sign_in()


@pytest.mark.asyncio
async def test_a_start_in_flight_at_a_key_removal_is_parked_once_published(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(esi, "read_launch_sign_in", lambda: esi.LaunchSignIn(False, "", False))
    manager = SessionManager(KiroCrewConfig())
    lock = manager._subagent_runtime_locks.setdefault("taskrunner:t:runtime", asyncio.Lock())
    await lock.acquire()

    _, complete = await manager.retire_kiro_identity_sessions(fingerprint="")

    assert complete is False, "the sweep does not wait for the start"
    task = _runtime(_ON_KEY, host_auth=False, key=_KEY)
    manager._subagent_runtimes["taskrunner:t:runtime"] = task  # type: ignore[index]
    lock.release()
    await await_until(asyncio.gather(*manager._background_tasks), what="the check after the start")

    assert task in manager._draining_subagent_runtimes and task.killed == []


@pytest.mark.asyncio
async def test_a_post_start_check_only_parks_its_own_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(esi, "read_launch_sign_in", lambda: esi.LaunchSignIn(False, _KEY, True))
    manager = SessionManager(KiroCrewConfig())
    key, other_key = "taskrunner:a:runtime", "taskrunner:b:runtime"
    lock = manager._subagent_runtime_locks.setdefault(key, asyncio.Lock())
    async with lock:
        await manager.retire_kiro_identity_sessions(fingerprint=_ON_VAULT, spare_children=True)
        task = _runtime(_ON_KEY, host_auth=False, key=_KEY)
        other = _runtime(_ON_KEY, host_auth=False, key=_KEY)
        manager._subagent_runtimes[key] = task  # type: ignore[index]
        manager._subagent_runtimes[other_key] = other  # type: ignore[index]
        other_lock = manager._subagent_runtime_locks.setdefault(other_key, asyncio.Lock())

    await await_until(asyncio.gather(*manager._background_tasks), what="the check after the start")

    assert key not in manager._subagent_runtimes
    assert manager._draining_subagent_runtimes == [task]
    assert manager._subagent_runtimes[other_key] is other
    assert manager._subagent_runtime_locks[key] is lock
    assert manager._subagent_runtime_locks[other_key] is other_lock
    assert task.killed == other.killed == []
