"""A stored memory text that a command cuts to 120 characters is marked.

``memory search``, ``memory retired``, ``memory audit``, ``security audit`` and
``memory carve`` print a stored text on one line and keep at most 120 characters of
it. A text past that prints those 120 characters and ``…`` after them; a text of 120
or fewer prints whole. Driven through ``kiro_crew.cli.main`` against a made-up store in
the per-test data home.
"""

from __future__ import annotations

import json
import unittest.mock
from collections.abc import Callable

import pytest

from kiro_crew import memory_schema
from kiro_crew.cli import main
from kiro_crew.config import loader as loader_mod
from kiro_crew.config.loader import config_dir
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, resolve_store_path
from kiro_crew.vector_memory import VectorMemoryStore

# ``carve`` writes ``config.json`` into the data home and drops the process-wide
# config cache, so two workers racing that global is a flake.
pytestmark = pytest.mark.xdist_group("memory_cli_cut_mark")

_MARK = "…"
_LEAD = "The user said their editor vim is the one they use every day. "
_SILO = "finance"
_RED = "\x1b[31m"
_RESET = "\x1b[0m"
_BELL = "\x07"


def _text(length: int) -> str:
    """A made-up text of exactly ``length`` characters that starts with ``_LEAD``."""
    filler = "".join(chr(97 + index % 26) for index in range(length))
    return (_LEAD + filler)[:length]


def _broken(plain: str) -> str:
    """``plain`` with two line breaks and a colour code inside its first 30 characters:
    seven stored characters more than ``plain``."""
    return plain[:10] + "\n" + plain[10:20] + _RED + plain[20:30] + "\n" + plain[30:]


def _coded(plain: str) -> str:
    """``plain`` with two colour codes and a bell inside its first 20 characters: ten
    stored characters more than ``plain``."""
    return plain[:10] + _RED + plain[10:20] + _RESET + _BELL + plain[20:]


def _run(*argv: str, capsys: pytest.CaptureFixture[str], exits: int | None = None) -> str:
    capsys.readouterr()
    with unittest.mock.patch("sys.argv", ["kirocrew", *argv]):
        if exits is None:
            main()
        else:
            with pytest.raises(SystemExit) as stopped:
                main()
            assert stopped.value.code == exits
    return capsys.readouterr().out


def _default_store() -> VectorMemoryStore:
    db_path = resolve_store_path(DEFAULT_MEMORY_STORE)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = VectorMemoryStore(db_path=db_path)
    store.init()
    return store


def _printed_search(text: str, capsys: pytest.CaptureFixture[str]) -> str:
    store = _default_store()
    try:
        assert store.write_episodic(text, source="test", importance=0.5) is True
    finally:
        store.close()
    with unittest.mock.patch("kiro_crew.cli_commands._memory_search_embedding", return_value=None):
        out = _run("memory", "search", "vim", "--layer", "vector", capsys=capsys)
    (line,) = [row for row in out.splitlines() if row.startswith("  [0.5] ")]
    return line.removeprefix("  [0.5] ")


def _printed_retired(text: str, capsys: pytest.CaptureFixture[str]) -> str:
    store = _default_store()
    try:
        assert store.write_episodic(text, source="test", importance=0.5) is True
        (row,) = store.db.execute("SELECT id FROM episodic_memories").fetchall()
        with store._db_lock, store.db:
            store._retire_one_episodic(row["id"], text, "pref.editor")
    finally:
        store.close()
    out = _run("memory", "retired", capsys=capsys)
    (line,) = [row for row in out.splitlines() if row.startswith("    ")]
    return line.removeprefix("    ")


def _finding(text: str) -> dict[str, str]:
    return {"type": "episodic", "key": "note-1", "warning": "odd phrase", "value": text}


def _printed_memory_audit(text: str, capsys: pytest.CaptureFixture[str]) -> str:
    with unittest.mock.patch("kiro_crew.cli_commands.scan_memory", return_value=[_finding(text)]):
        out = _run("memory", "audit", capsys=capsys)
    (line,) = [row for row in out.splitlines() if row.startswith("    ")]
    return line.removeprefix("    ")


def _printed_security_audit(text: str, capsys: pytest.CaptureFixture[str]) -> str:
    with unittest.mock.patch("kiro_crew.cli_commands.scan_memory", return_value=[_finding(text)]):
        # A finding ends the scan with status 1, so a script can gate on it.
        out = _run("security", "audit", capsys=capsys, exits=1)
    (line,) = [row for row in out.splitlines() if row.startswith("    ")]
    return line.removeprefix("    ")


def _printed_carve(text: str, capsys: pytest.CaptureFixture[str]) -> str:
    payload = {
        "memory_stores": {DEFAULT_MEMORY_STORE: {}, _SILO: {}},
        "default_memory_store": DEFAULT_MEMORY_STORE,
    }
    (config_dir() / "config.json").write_text(json.dumps(payload), encoding="utf-8")
    loader_mod._invalidate_config_cache()
    db_path = resolve_store_path(_SILO)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = VectorMemoryStore(db_path=db_path)
    try:
        store.init()
        facets = memory_schema.MemoryFacets(crew=_SILO)
        assert store.write_episodic(text, source="test", facets=facets) is True
    finally:
        store.close()
    out = _run("memory", "carve", "--store", _SILO, capsys=capsys)
    (line,) = [row for row in out.splitlines() if row.startswith("  [episode] ")]
    return line.split(": ", 1)[1]


_Printed = Callable[[str, pytest.CaptureFixture[str]], str]

# These four cut the stored text first and clean the cut line for the terminal after.
_CUT_THEN_CLEANED = [
    pytest.param(_printed_search, id="search"),
    pytest.param(_printed_retired, id="retired"),
    pytest.param(_printed_memory_audit, id="memory-audit"),
    pytest.param(_printed_security_audit, id="security-audit"),
]
_EVERY_COMMAND = [*_CUT_THEN_CLEANED, pytest.param(_printed_carve, id="carve")]


@pytest.mark.parametrize("printed", _EVERY_COMMAND)
def test_a_text_past_120_characters_prints_its_first_120_and_the_mark(
    printed: _Printed, capsys: pytest.CaptureFixture[str]
) -> None:
    text = _text(121)
    shown = printed(text, capsys)
    assert shown == text[:120] + _MARK
    assert len(shown) == 121


@pytest.mark.parametrize("printed", _EVERY_COMMAND)
def test_a_text_of_exactly_120_characters_prints_whole(
    printed: _Printed, capsys: pytest.CaptureFixture[str]
) -> None:
    text = _text(120)
    assert printed(text, capsys) == text


@pytest.mark.parametrize("printed", _CUT_THEN_CLEANED)
def test_the_cut_counts_the_stored_text_before_the_line_is_cleaned(
    printed: _Printed, capsys: pytest.CaptureFixture[str]
) -> None:
    plain = _text(123)
    stored = _broken(plain)
    assert len(stored) == 130
    # The first 120 stored characters end where ``plain[:113]`` does. Cleaning takes
    # the colour code out and shows each line break as four characters.
    assert printed(stored, capsys) == (
        plain[:10] + "\\x0a" + plain[10:30] + "\\x0a" + plain[30:113] + _MARK
    )


@pytest.mark.parametrize("printed", _CUT_THEN_CLEANED)
def test_a_text_of_120_stored_characters_prints_whole_when_cleaning_lengthens_it(
    printed: _Printed, capsys: pytest.CaptureFixture[str]
) -> None:
    plain = _text(113)
    stored = _broken(plain)
    assert len(stored) == 120
    shown = printed(stored, capsys)
    assert shown == plain[:10] + "\\x0a" + plain[10:30] + "\\x0a" + plain[30:]
    assert len(shown) == 121


def test_carve_cuts_what_is_left_once_the_control_codes_are_out(
    capsys: pytest.CaptureFixture[str],
) -> None:
    plain = _text(121)
    stored = _coded(plain)
    assert len(stored) == 131
    assert _printed_carve(stored, capsys) == plain[:120] + _MARK


def test_carve_prints_whole_a_text_of_120_characters_besides_its_control_codes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    plain = _text(120)
    stored = _coded(plain)
    assert len(stored) == 130
    assert _printed_carve(stored, capsys) == plain
