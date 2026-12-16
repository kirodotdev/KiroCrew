"""The context builders share one config memo entry for the whole settings tree.

Several config reads in ``context_assembly`` want the whole config object
(``derive`` returns its argument). Keyed by name, each such read kept its own
entry, so the first build after a gateway start or a config edit rebuilt the
settings tree once per name. The reads share the ``context.config`` entry, so
that first build rebuilds it once, and an edit of the config still reaches the
next build.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import resource_status
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, paths
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

_SESSION = "dashboard:one-config-entry"
_SENTINEL = object()


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    load_memo.forget()
    yield home
    load_memo.forget()


@pytest.fixture(autouse=True)
def _quiet_host(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the host readings the turn rail quotes when a ceiling is near.

    The pins sit on the floor patch stack, so a test's own ``monkeypatch.undo()``
    does not lift them.
    """
    _floor_monkeypatch.setattr(resource_status, "_read_available_gb", lambda: 32.0)
    _floor_monkeypatch.setattr(resource_status, "_read_measured_available_gb", lambda: 32.0)
    _floor_monkeypatch.setattr(resource_status, "_read_load_per_cpu", lambda _cpu_count: 0.1)
    _floor_monkeypatch.setattr(resource_status, "_read_agent_slice_tasks", lambda: (-1, -1, -1))
    _floor_monkeypatch.setattr(resource_status, "_memory_limit_out_of_view", lambda: False)
    _floor_monkeypatch.setattr(resource_status, "read_memory_pressure_level", lambda: None)


def _write_language(home: Path, language: str) -> None:
    config = home / "config.json"
    data = json.loads(config.read_text()) if config.exists() else {}
    data.setdefault("dashboard", {})["preferred_language"] = language
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(data))
    replace_with_retry(staged, config)


def _builder(tmp_path: Path) -> ContextBuilder:
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )


def _build(builder: ContextBuilder) -> str:
    msg, _ = builder.build_message("check the dock", False, session_key=_SESSION)
    return msg


def _is_identity(derive) -> bool:
    try:
        return derive(_SENTINEL) is _SENTINEL
    except Exception:
        return False


def _record_memo_reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool, int]]:
    """Record ``(entry name, derive is identity, config rebuilds it caused)`` per read,
    leaving the real memo and the real loader in place."""
    rebuilds = [0]
    real_resolved = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        rebuilds[0] += 1
        return real_resolved(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    real_memoized = load_memo.memoized
    reads: list[tuple[str, bool, int]] = []

    def recording(name, load, derive):
        identity = _is_identity(derive)
        before = rebuilds[0]
        value = real_memoized(name, load, derive)
        reads.append((name, identity, rebuilds[0] - before))
        return value

    monkeypatch.setattr(load_memo, "memoized", recording)
    return reads


def test_whole_config_reads_share_one_entry_and_one_rebuild(data_home, tmp_path, monkeypatch):
    _write_language(data_home, "fr")
    KiroCrewConfig.load()  # a first load may write normalized fields back
    load_memo.forget()
    reads = _record_memo_reads(monkeypatch)
    _build(_builder(tmp_path))
    whole = [
        (name, rebuilt)
        for name, identity, rebuilt in reads
        if identity and name.startswith("context.")
    ]
    assert len(whole) >= 2
    assert {name for name, _ in whole} == {"context.config"}
    assert sum(rebuilt for _, rebuilt in whole) == 1


def test_an_edited_config_reaches_the_next_build(data_home, tmp_path):
    _write_language(data_home, "fr")
    builder = _builder(tmp_path)
    _build(builder)
    assert "French" in _build(builder)
    _write_language(data_home, "es")
    edited = _build(builder)
    assert "Spanish" in edited
    assert "French" not in edited
