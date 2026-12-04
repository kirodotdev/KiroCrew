"""The gateway installs usearch the first time the memory index is turned on."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.dashboard import memory_index_install as mii
from kiro_crew.memory_index import store_index


def _cfg(mode: str = "on", backend: str = "local") -> Any:
    return SimpleNamespace(
        memory=SimpleNamespace(index=SimpleNamespace(mode=mode, backend=backend))
    )


class _State:
    def __init__(self) -> None:
        self.notes: list[tuple[str, str, str, dict]] = []

    def notify(self, kind: str, title: str, body: str, **kw: Any) -> None:
        self.notes.append((kind, title, body, kw))


@pytest.fixture(autouse=True)
def _fresh(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # `_switched_off` / `_tried_since` are reset by the suite floor
    # (conftest_resets_memory_index).
    _floor_monkeypatch.setattr(mii, "_lock", mii.LoopBoundLock())
    _floor_monkeypatch.setattr(store_index, "_backend_installs", 0)


def _present(monkeypatch: pytest.MonkeyPatch, *answers: bool) -> list[bool]:
    left = list(answers)
    monkeypatch.setattr(mii, "_installed", lambda: left.pop(0) if len(left) > 1 else left[0])
    return left


def test_only_an_index_on_the_local_backend_wants_usearch() -> None:
    assert mii.wanted(_cfg("on"))
    assert mii.wanted(_cfg("shadow"))
    assert not mii.wanted(_cfg("off"))
    assert not mii.wanted(_cfg("on", backend="exact"))
    assert not mii.wanted(SimpleNamespace())


def test_a_switch_on_installs_once_and_reopens_failed_indexes(monkeypatch) -> None:
    _present(monkeypatch, False, True)
    install = AsyncMock(return_value="")
    monkeypatch.setattr(mii, "_pip_install", install)
    state = _State()

    asyncio.run(mii.ensure(state, _cfg("on")))
    asyncio.run(mii.ensure(state, _cfg("on")))

    assert install.await_count == 1
    assert store_index._backend_installs == 1
    assert state.notes == []


def test_nothing_installs_when_usearch_is_already_there(monkeypatch) -> None:
    _present(monkeypatch, True)
    install = AsyncMock(return_value="")
    monkeypatch.setattr(mii, "_pip_install", install)

    asyncio.run(mii.ensure(_State(), _cfg("shadow")))

    install.assert_not_awaited()
    # usearch already present after a failed open: turning the index on retries that open.
    assert store_index._backend_installs == 1


def test_a_failure_rings_once_with_the_reason_and_the_way_back(monkeypatch) -> None:
    _present(monkeypatch, False)
    install = AsyncMock(return_value="usearch has no package for this computer")
    monkeypatch.setattr(mii, "_pip_install", install)
    state = _State()

    asyncio.run(mii.ensure(state, _cfg("on")))
    asyncio.run(mii.ensure(state, _cfg("on")))  # a later reload does not retry

    assert install.await_count == 1
    assert store_index._backend_installs == 0
    [(kind, title, body, kw)] = state.notes
    assert title == mii.NOTE_TITLE
    assert body.startswith("Usearch has no package for this computer.")
    assert "Settings → Advanced" in body
    assert kw == {"url": "/settings/advanced", "channel": "system.memory"}


def test_turning_it_off_and_on_again_tries_once_more(monkeypatch) -> None:
    _present(monkeypatch, False)
    install = AsyncMock(return_value="the download took too long")
    monkeypatch.setattr(mii, "_pip_install", install)
    state = _State()

    asyncio.run(mii.ensure(state, _cfg("on")))
    asyncio.run(mii.ensure(state, _cfg("off")))
    asyncio.run(mii.ensure(state, _cfg("on")))

    assert install.await_count == 2
    assert len(state.notes) == 2


def test_an_index_that_stays_off_changes_no_state() -> None:
    # Every gateway boot with the default `off` runs this; a second boot must not
    # move a module global (test/integration/test_boot_smoke.py).
    asyncio.run(mii.ensure(_State(), _cfg("off")))
    asyncio.run(mii.ensure(_State(), _cfg("off")))

    assert (mii._switched_off, mii._tried_since) == (0, None)


def test_an_install_that_does_not_load_is_a_failure(monkeypatch) -> None:
    _present(monkeypatch, False)
    monkeypatch.setattr(mii, "_pip_install", AsyncMock(return_value=""))
    state = _State()

    asyncio.run(mii.ensure(state, _cfg("on")))

    assert store_index._backend_installs == 0
    assert state.notes[0][2].startswith("Usearch installed but does not load.")


def test_a_raising_install_rings_instead_of_raising(monkeypatch) -> None:
    _present(monkeypatch, False)
    monkeypatch.setattr(mii, "_pip_install", AsyncMock(side_effect=OSError("disk full")))
    state = _State()

    asyncio.run(mii.ensure(state, _cfg("on")))

    assert "OSError: disk full" in state.notes[0][2]


def test_the_desktop_bundle_is_never_written(monkeypatch) -> None:
    monkeypatch.setattr(mii, "is_bundled_interpreter", lambda: True)
    pip = AsyncMock()
    monkeypatch.setattr(mii, "_ensure_pip_available", pip)

    reason = asyncio.run(mii._pip_install())

    assert "desktop app" in reason
    pip.assert_not_awaited()


def test_pip_installs_the_extras_pin_from_wheels_in_the_sandbox(monkeypatch) -> None:
    monkeypatch.setattr(mii, "is_bundled_interpreter", lambda: False)
    monkeypatch.setattr(mii, "_ensure_pip_available", AsyncMock(return_value=(True, "")))
    seen: dict[str, Any] = {}

    async def _wrap(argv, **kw):
        seen["argv"], seen["mode"] = argv, kw["mode"]
        return argv, None

    proc = MagicMock(returncode=1)
    proc.communicate = AsyncMock(
        return_value=(b"", b"ERROR: No matching distribution found for usearch<3,>=2.26.6\n")
    )

    async def _spawn(*argv, **kw):
        seen["env"] = kw["env"]
        return proc

    monkeypatch.setattr(mii, "wrap_argv_async", _wrap)
    monkeypatch.setattr(mii, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(mii, "create_subprocess_limited", _spawn)
    monkeypatch.setattr(mii, "minimal_env", lambda: {"PATH": "/usr/bin"})

    reason = asyncio.run(mii._pip_install())

    assert reason == "usearch has no package for this computer"
    assert seen["mode"] == "standard"
    assert seen["env"] == {"PATH": "/usr/bin"}
    assert "usearch==2.26.6" in seen["argv"]
    assert "numkong==7.8.6" in seen["argv"]
    assert "--only-binary=:all:" in seen["argv"]


def test_no_sandbox_is_a_reason_not_an_unsandboxed_install(monkeypatch) -> None:
    monkeypatch.setattr(mii, "is_bundled_interpreter", lambda: False)
    monkeypatch.setattr(mii, "_ensure_pip_available", AsyncMock(return_value=(True, "")))
    monkeypatch.setattr(
        mii,
        "wrap_argv_async",
        AsyncMock(side_effect=mii.SandboxUnavailableError("no backend", "no_backend", "none")),
    )
    spawn = AsyncMock()
    monkeypatch.setattr(mii, "create_subprocess_limited", spawn)

    assert "no sandbox" in asyncio.run(mii._pip_install())
    spawn.assert_not_awaited()
