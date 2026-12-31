"""``kirocrew knowledge`` prints stored names without their terminal control codes."""

from __future__ import annotations

import argparse

from kiro_crew import cli_knowledge
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.terminal_safe import safe_terminal_line

# A clipboard write, a window title, a clear-line code, a forged line and a tab.
_HOSTILE = "Team notes\x1b]52;c;SU5FUlQ=\x07\x1b]0;title\x07\x1b[2K\nforged\tcell"
_SHOWN = "Team notes\\x0aforged\\x09cell"


def _library(tmp_path, monkeypatch) -> str:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    path = home / "workspace" / "knowledge" / "knowledge.db"
    path.parent.mkdir(parents=True)
    return str(path)


def test_stats_prints_a_source_name_as_one_inert_cell(tmp_path, monkeypatch, capsys):
    store = KnowledgeStore(_library(tmp_path, monkeypatch))
    try:
        store.add_source(_HOSTILE, "folder", str(tmp_path / "docs"))
    finally:
        store.close()

    args = argparse.Namespace(knowledge_action="stats", json=False)
    assert cli_knowledge._knowledge(args) == 0

    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out
    header, row = out.splitlines()[-2:]
    assert row.startswith(f"  {_SHOWN}  ")
    # The counts stay under their headings: the width is that of the printed name.
    assert len(row) == len(header)


def test_a_printed_cell_stays_within_the_length_cap_after_tabs_are_spelled_out():
    assert len(cli_knowledge._cell("A" + "\t" * 500 + "B")) == len(safe_terminal_line("x" * 3000))


def test_dedup_prints_names_and_reason_inert(tmp_path, monkeypatch, capsys):
    KnowledgeStore(_library(tmp_path, monkeypatch)).close()
    rows = [{"loser": _HOSTILE, "winner": _HOSTILE, "reason": _HOSTILE, "items_deleted": 2}]
    monkeypatch.setattr(cli_knowledge, "dedup_sweep", lambda store, *, apply: rows)

    args = argparse.Namespace(knowledge_action="dedup", apply=False)
    assert cli_knowledge._knowledge(args) == 0

    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out
    assert out.count(_SHOWN) == 3
    assert not any(line.startswith("forged") for line in out.splitlines())
