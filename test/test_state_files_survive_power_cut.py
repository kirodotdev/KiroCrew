"""A state file is on the disk before it has its name.

A filesystem may write a rename before the data of the file it names. A power cut in
between leaves 0 bytes under the final name: an empty ``agent_model_state.json`` stops
every chat, and an empty config, server list, spec, skill or memory file is lost work.
Each writer below therefore syncs, except on the event loop, where a slow disk would
stall every chat.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
from pathlib import Path
from typing import Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web

from kiro_crew import agent_capabilities, agent_state, mcp_cleanup, onboarding_apply, skills_review
from kiro_crew.agent_parts import spec_files
from kiro_crew.atomic_write import on_event_loop
from kiro_crew.config.loader import (
    KiroCrewAgentConfig,
    KiroCrewConfig,
    config_path,
    write_config_atomically,
)
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard.agent_admin import fork_publish, template_lineage
from kiro_crew.dashboard.handlers import mcp_config_files
from kiro_crew.learn import LessonStore
from kiro_crew.session_map import SessionMap
from kiro_crew.skills import SkillsLoader

_SKILL = "---\nname: tidy\ndescription: Tidy a folder.\n---\n\n# Tidy\n\n{}\n"


def _agent_state(tmp: Path) -> Path:
    agent_state.set_model_managed("worker", True)
    return agent_state._state_path()


def _config(tmp: Path) -> Path:
    write_config_atomically(config_path(), {"agent": {}})
    return config_path()


def _mcp_page(tmp: Path) -> Path:
    path = config_dir() / "mcp.json"
    mcp_config_files._publish(path, {"mcpServers": {}})
    return path


def _mcp_cleanup(tmp: Path) -> Path:
    path = tmp / "mcp.json"
    path.write_text("{}")
    mcp_cleanup._replace_mcp_json('{"mcpServers": {}}', path)
    return path


def _onboarding(tmp: Path) -> Path:
    onboarding_apply._write_json(tmp / "mcp.json", {"mcpServers": {}})
    return tmp / "mcp.json"


def _spec(tmp: Path) -> Path:
    spec_files._atomic_json_write_unguarded(tmp / "worker.json", {"name": "worker"})
    return tmp / "worker.json"


def _fork(tmp: Path) -> Path:
    agent_capabilities._write_fork(tmp / "fork.json", {"name": "fork"})
    return tmp / "fork.json"


def _template(tmp: Path) -> Path:
    template_lineage._write_spec_file(tmp / "copy.json", {"name": "copy"})
    return tmp / "copy.json"


def _lessons(tmp: Path) -> Path:
    store = LessonStore(tmp / "lessons")
    store._write_all([])
    return store._path


def _new_skill(tmp: Path) -> Path:
    assert SkillsLoader(tmp / "skills").create_skill("tidy", _SKILL.format("one"))
    return tmp / "skills" / "tidy" / "SKILL.md"


def _saved_skill(tmp: Path) -> Path:
    path = _new_skill(tmp)
    before = path.stat().st_ino
    assert SkillsLoader(tmp / "skills").update_skill("tidy", _SKILL.format("two"))
    assert path.stat().st_ino != before
    return path


_WRITERS = [
    _agent_state,
    _config,
    _mcp_page,
    _mcp_cleanup,
    _onboarding,
    _spec,
    _fork,
    _template,
    _lessons,
    _new_skill,
    _saved_skill,
]


@pytest.fixture
def synced(monkeypatch) -> dict[int, int]:
    """Inode of every synced file -> its size at the last sync."""
    sizes: dict[int, int] = {}
    real_fsync = os.fsync

    def _fsync(fd: int) -> None:
        info = os.fstat(fd)
        sizes[info.st_ino] = info.st_size
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _fsync)
    return sizes


@pytest.mark.parametrize("write", _WRITERS, ids=lambda w: w.__name__.strip("_"))
def test_the_saved_file_was_synced_whole(
    write: Callable[[Path], Path], tmp_path: Path, synced: dict[int, int]
) -> None:
    info = write(tmp_path).stat()

    assert synced.get(info.st_ino) == info.st_size


@pytest.mark.parametrize(
    "write", [_agent_state, _config, _mcp_page, _spec], ids=lambda w: w.__name__.strip("_")
)
def test_a_save_on_the_event_loop_does_not_wait_for_the_disk(
    write: Callable[[Path], Path], tmp_path: Path, synced: dict[int, int]
) -> None:
    async def _on_the_loop() -> os.stat_result:
        return write(tmp_path).stat()

    assert asyncio.run(_on_the_loop()).st_ino not in synced


def test_the_session_map_syncs_its_deferred_flush_and_never_an_inline_write(
    synced: dict[int, int],
) -> None:
    path = config_dir() / "session_map.json"

    async def _run() -> None:
        smap = SessionMap()
        with smap.batched_save():
            smap.set("chat:1", "sid-1")
        assert path.stat().st_ino not in synced
        smap.set("chat:2", "sid-2")
        await smap.aflush()
        info = path.stat()
        assert synced.get(info.st_ino) == info.st_size
        await smap.aclose()

    asyncio.run(_run())
    assert "chat:2" in json.loads(path.read_text(encoding="utf-8"))


def test_a_session_map_sync_does_not_hold_up_an_inline_write(monkeypatch) -> None:
    """The slow part of a flush runs outside the lock an inline write waits for."""
    smap = SessionMap()
    held: list[bool] = []
    monkeypatch.setattr(os, "fsync", lambda fd: held.append(smap._io_lock.locked()))

    async def _run() -> None:
        smap.set("chat:1", "sid-1")
        await smap.aflush()
        await smap.aclose()

    asyncio.run(_run())
    assert held and not any(held)


@pytest.mark.parametrize("off_loop", [False, True], ids=["aflush", "flush-in-a-thread"])
def test_a_flush_syncs_a_map_that_was_last_written_inline(
    synced: dict[int, int], off_loop: bool
) -> None:
    """The inline write has landed, so only its sync is still owed."""
    path = config_dir() / "session_map.json"

    async def _run() -> None:
        smap = SessionMap()
        with smap.batched_save():
            smap.set("chat:1", "sid-1")
        await (asyncio.to_thread(smap.flush) if off_loop else smap.aflush())
        info = path.stat()
        assert synced.get(info.st_ino) == info.st_size
        await smap.aflush()
        assert path.stat().st_ino == info.st_ino
        await smap.aclose()

    asyncio.run(_run())
    assert "chat:1" in json.loads(path.read_text(encoding="utf-8"))


def test_a_template_copy_has_its_name_only_after_the_sync(monkeypatch, tmp_path: Path) -> None:
    """An empty copy under the final name would refuse every retry as taken."""
    dest = tmp_path / "copy.json"
    named: list[bool] = []
    monkeypatch.setattr(os, "fsync", lambda fd: named.append(dest.exists()))

    template_lineage._write_spec_file(dest, {"name": "copy"})

    assert named == [False]
    assert [p.name for p in tmp_path.iterdir()] == ["copy.json"]
    with pytest.raises(FileExistsError):
        template_lineage._write_spec_file(dest, {"name": "other"})
    assert json.loads(dest.read_text(encoding="utf-8"))["name"] == "copy"


def test_a_template_copy_lands_on_a_filesystem_without_hard_links(
    monkeypatch, tmp_path: Path, synced: dict[int, int]
) -> None:
    def _no_links(*args: object, **kwargs: object) -> None:
        raise PermissionError(errno.EPERM, "no hard links here")

    monkeypatch.setattr(os, "link", _no_links)
    info = _template(tmp_path).stat()

    assert synced.get(info.st_ino) == info.st_size
    assert [p.name for p in tmp_path.iterdir()] == ["copy.json"]


@pytest.mark.parametrize("replaces", [False, True], ids=["new", "replaces"])
def test_an_approved_script_is_synced_before_it_has_its_name(
    tmp_path: Path, synced: dict[int, int], replaces: bool
) -> None:
    source, live = tmp_path / "queued.py", tmp_path / "live.py"
    source.write_text("print('new')\n", encoding="utf-8")
    if replaces:
        live.write_text("old", encoding="utf-8")

    skills_review._copy_script(source, live)

    info = live.stat()
    assert synced.get(info.st_ino) == info.st_size
    assert live.read_text(encoding="utf-8") == "print('new')\n"
    assert source.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["live.py", "queued.py"]


@pytest.mark.parametrize(
    "handler",
    [fork_publish.api_agent_fork, fork_publish.api_agent_publish, fork_publish.api_agent_reset],
    ids=lambda h: h.__name__,
)
def test_a_template_action_does_not_wait_on_the_loop_for_a_state_file_sync(
    monkeypatch, handler: Callable
) -> None:
    """A writer holds the state file's lock while it syncs, so the lock is taken off the loop."""
    reads: list[bool] = []

    def _read(name: str, *, strict: bool = False) -> dict:
        reads.append(on_event_loop())
        return {"forked_from": "base", "private_to": "someone-else"}

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    monkeypatch.setattr(agent_state, "get_fork_info", _read)
    agents = config_dir() / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "copy.json").write_text(json.dumps({"name": "copy"}), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents)
    cfg = KiroCrewConfig()
    cfg.agents = {"designer": KiroCrewAgentConfig(kiro_agent="copy")}
    cfg.default_agent = "designer"
    cfg.save()
    request = MagicMock(spec=web.Request)
    request.method = "POST"
    request.match_info = {"name": "copy"}
    request.app = {"state": MagicMock()}
    request.json = AsyncMock(return_value={"crew": "designer", "name": "shared"})

    asyncio.run(handler(request))

    assert reads and not any(reads)
