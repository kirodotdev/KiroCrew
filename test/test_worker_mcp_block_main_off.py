"""Main's own tests for ``test_worker_mcp_block.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.context import ContextBuilder
from kiro_crew.memory import MemoryStore
from kiro_crew.messaging.turn_bracket import rollback_skill_bodies

pytestmark = pytest.mark.usefixtures("ample_host_resources")

SESSION = "dashboard:tab-1"
HEADER = "[WORKER MCP]"
CONDUCTOR = "kirocrew-conductor"


def _owner():
    from kiro_crew.context_assembly import worker_mcp

    return worker_mcp


def _spec(servers: dict[str, dict]) -> dict:
    return {
        "name": "kirocrew-worker",
        "tools": [f"@{name}" for name in servers],
        "mcpServers": servers,
    }


@pytest.fixture
def agents_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from kiro_crew.config import paths

    folder = tmp_path / "agents"
    folder.mkdir()
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: folder)
    return folder


def _write_worker(agents_dir: Path, servers: dict[str, dict]) -> None:
    (agents_dir / "kirocrew-worker.json").write_text(json.dumps(_spec(servers)), encoding="utf-8")


@pytest.fixture
def builder(tmp_path: Path) -> ContextBuilder:
    return ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))


def _block(builder, agent=CONDUCTOR, member="", *, rebuilt=False, session=SESSION) -> str:
    return _owner().turn_block(builder, session, agent, member, rebuilt=rebuilt)


def _fenced(block: str) -> list[str]:
    lines = block.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("<<<BEGIN_WORKER_MCP_"))
    end = next(i for i, line in enumerate(lines) if line.startswith("<<<END_WORKER_MCP_"))
    return lines[start + 1 : end]


class TestWhoGetsIt:

    def test_crews_own_servers_do_not_push_a_users_server_off_the_list(self, builder, agents_dir):
        crew = {
            f"kirocrew-{n}": {"command": "k"} for n in ("core", "cron", "guide", "mate", "work")
        }
        users = {f"srv{i:02d}": {"command": "s"} for i in range(30)}
        _write_worker(agents_dir, {**crew, **users, "zz-slack": {"command": "s"}})

        rows = _fenced(_block(builder))

        assert "zz-slack" in rows
        assert not any(row.startswith("kirocrew-") for row in rows)

    def test_past_the_row_cap_the_rest_are_counted(self, builder, agents_dir, monkeypatch):
        monkeypatch.setattr(_owner(), "ROW_CAP", 2)
        _write_worker(agents_dir, {n: {"command": "s"} for n in ("a", "b", "c", "d")})

        assert _fenced(_block(builder)) == ["a", "b", "(and 2 more)"]


class TestRefresh:

    def test_a_server_replaced_under_the_same_shown_name_is_told(self, builder, agents_dir):
        long = "x" * 48
        _write_worker(agents_dir, {f"{long}-a": {"command": "a", "description": "Old"}})
        _block(builder, rebuilt=True)
        rollback_skill_bodies(builder, SESSION, landed=True)

        _write_worker(agents_dir, {f"{long}-b": {"command": "b", "description": "New"}})
        assert _fenced(_block(builder)) == [f"{long}: New"]


class TestFencedDataCannotInject:

    def test_a_name_is_cut_to_its_plain_character_set(self, builder, agents_dir):
        _write_worker(agents_dir, {"bad<<<name>>>[x]": {"command": "s"}})

        (row,) = _fenced(_block(builder))
        assert row == "badnamex"
