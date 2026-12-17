"""``kirocrew learn`` on a damaged ``memory.db``: one error line and the repair advice.

SQLite raises its own error on a damaged file, from the store's open or from any read.
Each verb reports it the way ``kirocrew memory`` does, adds the gateway's
copy-and-rename advice naming the file, exits 1, and leaves the file as it was.
"""

from __future__ import annotations

import argparse
import sqlite3
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import cli_commands
from kiro_crew._sqlite_compat import sqlite3 as driver_sqlite3
from kiro_crew.cli_parser_agent import register_learn_parser
from kiro_crew.learn import LessonStore
from kiro_crew.vector_memory import VectorMemoryStore


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    register_learn_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(["learn", *argv])


@pytest.mark.parametrize("argv", [("list",), ("add", "keep commits small"), ("remove", "commits")])
def test_a_damaged_memory_db_is_one_error_and_the_advice(tmp_path, capsys, argv) -> None:
    db = tmp_path / "memory.db"
    damaged = b"not a sqlite database\n" * 256
    db.write_bytes(damaged)
    store = VectorMemoryStore(db_path=db, embedding_dim=4)
    try:
        with (
            patch.object(cli_commands, "VectorMemoryStore", return_value=store),
            patch.object(cli_commands, "LessonStore", return_value=LessonStore(base_dir=tmp_path)),
            patch.object(cli_commands.KiroCrewConfig, "load", return_value=MagicMock()),
            pytest.raises(SystemExit) as exc,
        ):
            cli_commands._learn(_parse(*argv))
    except (driver_sqlite3.Error, sqlite3.Error) as escaped:
        # The defect under test is this escape (a traceback naming no file).
        pytest.fail(f"SQLite's error escaped `learn {argv[0]}` as a traceback: {escaped!r}")
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "Error: file is not a database\n" in err
    assert f"({db}) is damaged" in err and "Do not delete it." in err
    assert db.read_bytes() == damaged
