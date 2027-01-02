"""A ``-`` free-text argument reads its text from stdin, as ``chat -m -`` does.

Windows PowerShell 5.1 drops a native argument's embedded double quotes before
Python starts. A pipe keeps them, so ``learn add``, the ``cron add`` message,
``cron update --message`` and ``cron preview --message`` take ``-`` for stdin.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import cli_commands, cli_commands_cron
from kiro_crew.cli_parser_agent import register_cron_parser, register_learn_parser
from kiro_crew.vector_memory import VectorMemoryStore

_QUOTED = 'say "hi" now'


def _pipe(monkeypatch, data: bytes, *, tty: bool = False) -> None:
    stream = io.TextIOWrapper(io.BytesIO(data))
    monkeypatch.setattr(stream, "isatty", lambda: tty)
    monkeypatch.setattr(sys, "stdin", stream)


def _parse(register, *argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers(dest="command"))
    return parser.parse_args(list(argv))


def _learn_stored(tmp_path, monkeypatch, data: bytes) -> list[str]:
    _pipe(monkeypatch, data)
    store = VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    store.init()
    cfg = MagicMock()
    cfg.memory.lesson_origin_gate = "off"
    try:
        with (
            patch.object(cli_commands, "VectorMemoryStore", return_value=store),
            patch.object(cli_commands, "LessonStore", return_value=MagicMock()),
            patch.object(cli_commands.KiroCrewConfig, "load", return_value=cfg),
            patch("kiro_crew.cloud.aws._in_agent_session", return_value=False),
        ):
            cli_commands._learn(_parse(register_learn_parser, "learn", "add", "-"))
    finally:
        store.close()
    reader = VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    reader.init()
    try:
        return [json.loads(e["value_json"])["rule"] for e in reader.get_lessons()]
    finally:
        reader.close()


def test_learn_add_dash_stores_the_piped_rule_with_its_quotes(tmp_path, monkeypatch):
    assert _learn_stored(tmp_path, monkeypatch, _QUOTED.encode() + b"\r\n") == [_QUOTED]


def test_learn_add_dash_refuses_a_terminal_stdin(tmp_path, monkeypatch, capsys):
    _pipe(monkeypatch, b"", tty=True)
    with pytest.raises(SystemExit) as exc:
        cli_commands._learn(_parse(register_learn_parser, "learn", "add", "-"))
    assert (exc.value.code, "learn add -" in capsys.readouterr().err) == (1, True)


def _cron_message(monkeypatch, data: bytes, *argv: str) -> str:
    """The message the cron verb named by *argv* goes on with."""
    _pipe(monkeypatch, data)
    seen: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.cron_service.store_location.sandbox_store_refusal", lambda *a, **k: None
    )
    monkeypatch.setattr(cli_commands, "CronService", MagicMock())
    monkeypatch.setattr(cli_commands_cron, "_cron_add", lambda svc, a: seen.append(a.message))
    monkeypatch.setattr(cli_commands_cron, "_cron_preview", lambda a: seen.append(a.message))
    cli_commands_cron._cron_dispatch(_parse(register_cron_parser, "cron", *argv))
    return seen[0]


@pytest.mark.parametrize(
    "argv",
    [
        ("add", "job", "-", "--every", "1h"),
        ("preview", "job.py:run", "--message", "-"),
    ],
)
def test_a_cron_message_dash_reads_the_piped_text(monkeypatch, argv):
    assert _cron_message(monkeypatch, _QUOTED.encode() + b"\r\n", *argv) == _QUOTED


def test_a_sandboxed_caller_gets_the_store_refusal_before_any_read(monkeypatch, capsys):
    _pipe(monkeypatch, b"", tty=True)
    monkeypatch.setattr(
        "kiro_crew.cron_service.store_location.sandbox_store_refusal", lambda *a, **k: "REFUSED"
    )
    monkeypatch.setattr("kiro_crew.cli_cron_gateway.script_cron_caller", lambda: False)
    args = _parse(register_cron_parser, "cron", "add", "job", "-", "--every", "1h")
    with pytest.raises(SystemExit):
        cli_commands_cron._cron_dispatch(args)
    assert capsys.readouterr().err.strip() == "REFUSED"


def test_a_command_job_keeps_a_literal_dash_message(monkeypatch):
    argv = ("add", "disk", "-", "--every", "600", "--command", "df -h /")
    assert _cron_message(monkeypatch, b"never read", *argv) == "-"


def test_a_blank_command_is_an_agent_job_whose_dash_reads_stdin(monkeypatch):
    argv = ("add", "daily", "-", "--every", "1h", "--command", " ")
    assert _cron_message(monkeypatch, b"send report\n", *argv) == "send report"


def test_a_closed_stdin_is_refused_with_the_argument_named(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", None)
    with pytest.raises(SystemExit) as exc:
        cli_commands._learn(_parse(register_learn_parser, "learn", "add", "-"))
    assert (exc.value.code, "learn add -" in capsys.readouterr().err) == (1, True)
