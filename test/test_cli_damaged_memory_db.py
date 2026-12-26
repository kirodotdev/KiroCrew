"""``kirocrew consolidate`` and ``kirocrew run`` on a damaged ``memory.db``.

SQLite raises its own error when the store opens a damaged file. Each command reports
it the way ``kirocrew memory`` and ``kirocrew learn`` do: one ``Error:`` line, the
gateway's copy-and-rename advice naming the file, exit 1, and the file left as it was.
"""

from __future__ import annotations

import argparse
import asyncio
import sqlite3
from unittest.mock import patch

import pytest
from test_cli_server_more_coverage_lifecycle import (  # noqa: F401 -- the fixture is requested by name
    _Result,
    _spec,
    taskrunner_env,
)

from kiro_crew import cli_server
from kiro_crew._sqlite_compat import sqlite3 as driver_sqlite3
from kiro_crew.memory_startup import exit_if_memory_db_damaged
from kiro_crew.vector_memory import VectorMemoryStore

_DAMAGED = b"not a sqlite database\n" * 256


def _damaged_store(tmp_path) -> tuple[VectorMemoryStore, object]:
    db = tmp_path / "memory.db"
    db.write_bytes(_DAMAGED)
    return VectorMemoryStore(db_path=db, embedding_dim=4), db


def _assert_reported(capsys, db) -> None:
    err = capsys.readouterr().err
    assert "Error: file is not a database\n" in err
    assert f"({db}) is damaged" in err and "Do not delete it." in err
    assert db.read_bytes() == _DAMAGED


@pytest.mark.parametrize("session_key", [None, "some-session"])
def test_consolidate_on_a_damaged_memory_db_is_one_error_and_the_advice(
    tmp_path, capsys, session_key
) -> None:
    from kiro_crew.cli import _consolidate_cmd

    store, db = _damaged_store(tmp_path)
    args = argparse.Namespace(session_key=session_key, consolidate_all=session_key is None)
    try:
        with (
            patch("kiro_crew.cli.sel"),
            patch("kiro_crew.cli.SkillsLoader"),
            patch("kiro_crew.cli.SessionManager"),
            patch("kiro_crew.cli.MemoryStore"),
            patch("kiro_crew.cli.KiroCrewConfig"),
            patch("kiro_crew.cli.build_provider_factory"),
            patch("kiro_crew.cli.ConversationLog"),
            patch("kiro_crew.cli.HistoryConsolidator") as consolidator,
            patch("kiro_crew.vector_memory.VectorMemoryStore", return_value=store),
            pytest.raises(SystemExit) as exc,
        ):
            _consolidate_cmd(args)
    except (driver_sqlite3.Error, sqlite3.Error) as escaped:
        pytest.fail(f"SQLite's error escaped `consolidate` as a traceback: {escaped!r}")
    assert exc.value.code == 1
    consolidator.assert_not_called()
    _assert_reported(capsys, db)


def test_run_on_a_damaged_memory_db_is_one_error_and_the_advice(
    taskrunner_env, monkeypatch, tmp_path, capsys  # noqa: F811
) -> None:
    store, db = _damaged_store(tmp_path)
    monkeypatch.setattr(cli_server, "VectorMemoryStore", lambda **kw: store)
    taskrunner_env["install_runner"](_Result("completed"))
    args = argparse.Namespace(
        spec=str(_spec(tmp_path)), no_test=True, fresh=False, timeout=0, name=""
    )
    try:
        with pytest.raises(SystemExit) as exc:
            asyncio.run(cli_server._run_task(args))
    except (driver_sqlite3.Error, sqlite3.Error) as escaped:
        pytest.fail(f"SQLite's error escaped `run` as a traceback: {escaped!r}")
    assert exc.value.code == 1
    assert "ran" not in taskrunner_env
    _assert_reported(capsys, db)


@pytest.mark.parametrize(
    "error",
    [
        sqlite3.OperationalError("database is locked"),
        sqlite3.OperationalError("unable to open database file"),
        OSError("permission denied"),
    ],
)
def test_any_other_open_error_is_left_for_the_caller_to_raise(tmp_path, capsys, error) -> None:
    assert exit_if_memory_db_damaged(tmp_path / "memory.db", error) is None
    assert capsys.readouterr().err == ""
