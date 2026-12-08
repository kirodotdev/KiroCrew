"""``memory list`` / ``search`` / ``stats`` read the store ``--store`` names.

Each test plants a row in a named store and another in the default store, so "the
named store answered" and "some store answered" are different assertions.
"""

from __future__ import annotations

import argparse
import json

import pytest

from kiro_crew import cli_commands as cc
from kiro_crew import cli_commands_memory
from kiro_crew.cli_parser_agent import register_memory_parser
from kiro_crew.config import loader as loader_mod
from kiro_crew.config.loader import config_dir
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, resolve_store_path
from kiro_crew.vector_memory import VectorMemoryStore

# Each test writes ``config.json`` into its own data home and drops the process-wide
# config cache, so two workers racing that global is a flake.
pytestmark = pytest.mark.xdist_group("memory_cli_store_scope")

_ACME = "acme"
_ACME_KEY = "project.acme.owner"
_GLOBAL_KEY = "project.global.only"
_ACME_EPISODE = "The acme crew rotated the ledger signing key."
_GLOBAL_EPISODE = "The default crew rotated the ledger signing key."


@pytest.fixture
def seeded():
    """``acme`` and the default store each hold one fact and one episode."""
    payload = {
        "memory_stores": {
            DEFAULT_MEMORY_STORE: {},
            _ACME: {"owner_member": "", "memory_version": 1},
        },
        "default_memory_store": DEFAULT_MEMORY_STORE,
    }
    (config_dir() / "config.json").write_text(json.dumps(payload), encoding="utf-8")
    loader_mod._invalidate_config_cache()
    opened: list[VectorMemoryStore] = []
    try:
        for name, key, episode in (
            (_ACME, _ACME_KEY, _ACME_EPISODE),
            (DEFAULT_MEMORY_STORE, _GLOBAL_KEY, _GLOBAL_EPISODE),
        ):
            db_path = resolve_store_path(name)
            db_path.parent.mkdir(parents=True, exist_ok=True)
            store = VectorMemoryStore(db_path=db_path)
            opened.append(store)
            store.init()
            store.set_semantic(key, "raymond", 0.9, "test")
            assert store.write_episodic(episode, source="test", importance=0.7) is True
        yield None
    finally:
        for store in opened:
            store.close()


def _ns(**kw: object) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    register_memory_parser(parser.add_subparsers(dest="command"))
    return parser


@pytest.mark.parametrize("verb", ["list", "stats"])
def test_the_parser_accepts_store_on_the_read_verbs(verb: str) -> None:
    args = _parser().parse_args(["memory", verb, "--store", _ACME])
    assert args.store == _ACME


def test_search_parses_store_and_omitted_store_stays_none() -> None:
    parser = _parser()
    assert parser.parse_args(["memory", "search", "q", "--store", _ACME]).store == _ACME
    assert parser.parse_args(["memory", "search", "q"]).store is None


def test_list_reads_the_named_store_and_not_the_default(
    seeded, capsys: pytest.CaptureFixture[str]
) -> None:
    cc._memory_cmd(_ns(mem_action="list", store=_ACME))
    out = capsys.readouterr().out
    assert _ACME_KEY in out
    assert _GLOBAL_KEY not in out


def test_an_omitted_store_still_lists_the_default(
    seeded, capsys: pytest.CaptureFixture[str]
) -> None:
    cc._memory_cmd(_ns(mem_action="list", store=None))
    out = capsys.readouterr().out
    assert _GLOBAL_KEY in out
    assert _ACME_KEY not in out


def test_stats_counts_the_named_store(seeded, capsys: pytest.CaptureFixture[str]) -> None:
    cc._memory_cmd(_ns(mem_action="stats", store=_ACME))
    assert "Semantic: 1 active" in capsys.readouterr().out


def test_search_on_a_named_store_finds_only_its_episodes(
    seeded, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under the default ``all`` layer, too: the markdown layer is the default's."""
    called: list[object] = []
    monkeypatch.setattr(cli_commands_memory, "_memory_search_embedding", lambda s, q: None)
    monkeypatch.setattr(cli_commands_memory, "_memory_search_history", called.append)
    cc._memory_cmd(_ns(mem_action="search", query="acme", layer="all", store=_ACME))
    out = capsys.readouterr().out
    assert _ACME_EPISODE[:40] in out
    assert "Episodic recall:" not in out
    assert called == []


def test_search_history_on_a_named_store_is_refused(
    seeded, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cc._memory_cmd(_ns(mem_action="search", query="acme", layer="history", store=_ACME))
    assert exc.value.code == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "has no history layer" in err


@pytest.mark.parametrize("name", ["", "  ", f"{DEFAULT_MEMORY_STORE} "])
@pytest.mark.parametrize("layer", ["history", "all"])
def test_search_with_an_empty_or_padded_store_is_refused(
    seeded,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    layer: str,
) -> None:
    called: list[object] = []
    monkeypatch.setattr(cli_commands_memory, "_memory_search_history", called.append)
    with pytest.raises(SystemExit) as exc:
        cc._memory_cmd(_ns(mem_action="search", query="ledger", layer=layer, store=name))
    assert exc.value.code == 1
    assert called == []
    assert capsys.readouterr().out == ""


def test_an_undeclared_store_is_refused_on_a_read(
    seeded, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cc._memory_cmd(_ns(mem_action="stats", store="nosuchstore"))
    assert exc.value.code == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "'nosuchstore' is unavailable" in err
