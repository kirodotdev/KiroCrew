"""The remembered spec names: what they spare a lookup, and what they never change."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew import agent_discovery, agent_spec_names
from kiro_crew.agent_discovery import AmbiguousAgentSpecError
from kiro_crew.atomic_write import replace_with_retry

STAMP = 1_700_000_000


@pytest.fixture(autouse=True)
def _nothing_remembered(_floor_monkeypatch):
    """An empty memory, and a clock far past every file this test writes."""
    _floor_monkeypatch.setattr(agent_spec_names, "_NAMES", {})
    _floor_monkeypatch.setattr(
        agent_spec_names, "time", SimpleNamespace(time=lambda: 4_000_000_000.0)
    )


@pytest.fixture
def agents(tmp_path: Path) -> Path:
    folder = tmp_path / "agents"
    folder.mkdir()
    for i in range(12):
        _spec(folder / f"file-{i:02d}.json", f"agent-{i:02d}")
    return folder


def _spec(path: Path, name: object, **extra: object) -> Path:
    path.write_text(json.dumps({"name": name, **extra}), encoding="utf-8")
    os.utime(path, (STAMP, STAMP))
    return path


@pytest.fixture
def opened(monkeypatch) -> list[str]:
    """The spec files the lookup opened, in order."""
    seen: list[str] = []
    real = agent_mod._read_spec_capped

    def read(path, **kwargs):
        seen.append(path.name)
        return real(path, **kwargs)

    monkeypatch.setattr(agent_mod, "_read_spec_capped", read)
    return seen


def test_a_second_lookup_opens_only_the_file_that_can_be_the_answer(agents, opened):
    assert agent_mod.agent_spec_path("agent-03", agents_dir=agents) == agents / "file-03.json"
    assert len(opened) == 12
    opened.clear()
    assert agent_mod.agent_spec_path("agent-07", agents_dir=agents) == agents / "file-07.json"
    assert opened == ["file-07.json"]


def test_a_name_no_spec_declares_opens_nothing_once_the_folder_is_known(agents, opened):
    assert agent_mod.agent_spec_path("nobody", agents_dir=agents) is None
    opened.clear()
    assert agent_mod.agent_spec_path("nobody", agents_dir=agents) is None
    assert opened == []


def test_the_file_named_after_the_agent_is_always_read(agents, opened):
    """It answers by its filename whatever it declares, so it is never passed over."""
    other = _spec(agents / "wanted.json", "declares-another")
    assert agent_mod.agent_spec_path("wanted", agents_dir=agents) == other
    opened.clear()
    assert agent_mod.agent_spec_path("wanted", agents_dir=agents) == other
    assert opened == ["wanted.json"]


def test_a_rewritten_spec_is_found_under_its_new_name(agents):
    assert agent_mod.agent_spec_path("agent-04", agents_dir=agents) == agents / "file-04.json"
    # Same length, same modification time: what moves is the change time the kernel keeps
    # (or, on a system without one, the replaced file's own number).
    fresh = _spec(agents / "incoming.tmp", "agent-XX")
    replace_with_retry(fresh, agents / "file-04.json")
    assert agent_mod.agent_spec_path("agent-XX", agents_dir=agents) == agents / "file-04.json"
    assert agent_mod.agent_spec_path("agent-04", agents_dir=agents) is None


def test_a_second_claimant_written_later_is_still_ambiguous(agents):
    assert agent_mod.agent_spec_path("agent-01", agents_dir=agents) == agents / "file-01.json"
    _spec(agents / "late.json", "agent-01")
    with pytest.raises(AmbiguousAgentSpecError):
        agent_mod.agent_spec_path("agent-01", agents_dir=agents)


def test_the_declared_name_resolver_opens_the_files_that_can_claim_the_name(agents, monkeypatch):
    agent_mod.claimed_agent_names(agents)
    read, seen = agent_discovery._read_agent_spec, []
    monkeypatch.setattr(
        agent_discovery,
        "_read_agent_spec",
        lambda path, **kw: seen.append(path.name) or read(path, **kw),
    )

    def claim(name: str):
        return agent_discovery.declared_spec_claim(agents, name, operation="t", source="t")

    found = claim("agent-03")
    assert found is not None and found.path == agents / "file-03.json"
    assert claim("nobody") is None
    assert seen == ["file-03.json"]
    # A remembered file that comes to claim the name, under the same modification time.
    _spec(agents / "file-05.json", "agent-03", prompt="another")
    with pytest.raises(AmbiguousAgentSpecError):
        claim("agent-03")


def test_a_link_put_in_place_of_a_remembered_spec_is_refused(agents, tmp_path, opened):
    assert agent_mod.agent_spec_path("agent-05", agents_dir=agents) == agents / "file-05.json"
    outside = _spec(tmp_path / "outside.json", "agent-05")
    (agents / "file-05.json").unlink()
    (agents / "file-05.json").symlink_to(outside)
    opened.clear()
    assert agent_mod.agent_spec_path("agent-05", agents_dir=agents) is None
    assert opened == []


def test_a_file_written_within_one_clock_tick_is_not_remembered(agents, opened, monkeypatch):
    """A second write in the tick of the first would leave every timestamp equal."""
    first = min(max(p.stat().st_mtime, p.stat().st_ctime) for p in agents.iterdir())
    clock = SimpleNamespace(time=lambda: first + agent_spec_names.SETTLED_SECS / 2)
    monkeypatch.setattr(agent_spec_names, "time", clock)
    agent_mod.agent_spec_path("agent-00", agents_dir=agents)
    opened.clear()
    agent_mod.agent_spec_path("agent-00", agents_dir=agents)
    assert len(opened) == 12


def test_a_file_that_is_no_spec_is_read_again(agents, opened):
    """It may be unreadable for the moment only, so nothing is concluded from it."""
    (agents / "broken.json").write_text("{", encoding="utf-8")
    agent_mod.agent_spec_path("agent-00", agents_dir=agents)
    opened.clear()
    agent_mod.agent_spec_path("agent-00", agents_dir=agents)
    assert sorted(opened) == ["broken.json", "file-00.json"]


def test_what_is_remembered_is_bounded(agents, monkeypatch):
    monkeypatch.setattr(agent_spec_names, "MAX_FILES", 5)
    agent_mod.agent_spec_path("agent-00", agents_dir=agents)
    kept = [Path(p).name for p in agent_spec_names._NAMES]
    assert kept == [f"file-{i:02d}.json" for i in range(7, 12)]


def test_a_name_too_long_for_an_agent_is_not_kept(tmp_path):
    path = _spec(tmp_path / "long.json", "n" * (agent_spec_names.MAX_NAME_CHARS + 1))
    assert agent_mod._scanned_name(path) is not None
    assert agent_spec_names._NAMES == {}
