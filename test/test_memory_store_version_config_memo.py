"""``memory_store_version`` answers a named store from the config memo.

The lookup runs on every context build, spawn and cron identity check of a chat
bound to a named store. It reads one field of the store's declaration, so it goes
through ``load_memo.memoized`` and rebuilds the settings tree only when the config
files change. Rebuilds are counted on ``KiroCrewConfig._load_resolved``; replacing
``KiroCrewConfig.load`` itself would switch the memo off by design.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from member_memory_helpers import forget_declared_stores, write_member_home

from kiro_crew import memory_stores
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, paths
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.memory_stores import UnknownMemoryStore, memory_store_version


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    load_memo.forget()
    forget_declared_stores(monkeypatch)
    yield home
    load_memo.forget()


@pytest.fixture
def rebuilds(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One entry per full config rebuild; the real ``load`` stays bound."""
    seen: list[int] = []
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        seen.append(1)
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return seen


def _rewrite(home: Path, text: str) -> None:
    staged = home / "config.json.tmp"
    staged.write_text(text, encoding="utf-8")
    replace_with_retry(staged, home / "config.json")


def _declare(home: Path, *members: str, versions: dict[str, object] | None = None) -> None:
    config = write_member_home(home, *members)
    for name, version in (versions or {}).items():
        config["memory_stores"][name]["memory_version"] = version
    _rewrite(home, json.dumps(config))


def _settle(rebuilds: list[int]) -> None:
    """Let the first load write its normalized config back, then start counting from zero."""
    KiroCrewConfig.load()
    KiroCrewConfig.load()
    load_memo.forget()
    rebuilds.clear()


def test_fifty_calls_for_a_named_store_rebuild_the_config_once(data_home, rebuilds):
    _declare(data_home, "alice")
    _settle(rebuilds)
    for _ in range(50):
        assert memory_store_version("member-alice") == 2
    assert len(rebuilds) == 1


def test_a_second_named_store_costs_no_further_rebuild(data_home, rebuilds):
    _declare(data_home, "alice", "bob", versions={"member-bob": 1})
    _settle(rebuilds)
    assert memory_store_version("member-alice") == 2
    after_first = len(rebuilds)
    assert memory_store_version("member-bob") == 1
    assert memory_store_version("member-alice") == 2
    assert len(rebuilds) == after_first


def test_a_config_change_is_seen_by_the_next_call(data_home, rebuilds):
    _declare(data_home, "alice", versions={"member-alice": 1})
    assert memory_store_version("member-alice") == 1
    _declare(data_home, "alice", versions={"member-alice": 2})
    _invalidate_config_cache()
    assert memory_store_version("member-alice") == 2
    _declare(data_home, "bob")
    _invalidate_config_cache()
    with pytest.raises(UnknownMemoryStore, match="declaration is unavailable"):
        memory_store_version("member-alice")
    assert memory_store_version("member-bob") == 2


def test_an_undeclared_name_raises_on_every_call(data_home, rebuilds):
    _declare(data_home, "alice")
    for _ in range(3):
        with pytest.raises(UnknownMemoryStore, match="Memory store declaration is unavailable"):
            memory_store_version("member-nobody")


@pytest.mark.parametrize("name", ["../escape", "a b", "member-.x", "x" * 300])
def test_an_invalid_name_raises_the_name_error_on_every_call(data_home, name):
    _declare(data_home, "alice")
    for _ in range(2):
        with pytest.raises(UnknownMemoryStore, match="invalid memory store name"):
            memory_store_version(name)


@pytest.mark.parametrize("bad", [True, "2", 3, 0, 2.0, None])
def test_a_version_other_than_the_int_1_or_2_is_unavailable(data_home, bad):
    _declare(data_home, "alice", versions={"member-alice": bad})
    for _ in range(2):
        with pytest.raises(UnknownMemoryStore, match="declaration is unavailable"):
            memory_store_version("member-alice")


def test_the_default_store_answers_one_without_a_rebuild(data_home, rebuilds):
    _declare(data_home, "alice")
    for name in ("", memory_stores.DEFAULT_MEMORY_STORE):
        for _ in range(10):
            assert memory_store_version(name) == 1
    assert rebuilds == []


def test_a_repaired_config_is_read_after_an_unparseable_one(data_home):
    _declare(data_home, "alice")
    assert memory_store_version("member-alice") == 2
    _rewrite(data_home, "{ not json")
    _invalidate_config_cache()
    for _ in range(3):
        with pytest.raises(UnknownMemoryStore, match="declaration is unavailable"):
            memory_store_version("member-alice")
    _declare(data_home, "alice")
    _invalidate_config_cache()
    assert memory_store_version("member-alice") == 2
