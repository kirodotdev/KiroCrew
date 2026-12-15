"""A script cron's ``kirocrew cron`` writes go through the gateway's cron tools.

The cron store is read-only inside the sandbox, and a script cron's child runs there.
The child carries its job's own identity (``cron:<job id>`` plus the run's token), so a
store-writing verb is sent as that job's cron tool call instead of being refused. An
agent turn carries no script-child marker and stays refused before anything is sent.
"""

from __future__ import annotations

import argparse
import os
import shlex
from pathlib import Path

import pytest

from kiro_crew.cli_parser_agent import register_cron_parser
from kiro_crew.cron import CronService
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.sandbox_unavailable import CRON_SCRIPT_CHILD_ENV


def _parse(line: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    register_cron_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(["cron", *shlex.split(line)])


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")
    monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
    monkeypatch.delenv(CRON_SCRIPT_CHILD_ENV, raising=False)
    return tmp_path


@pytest.fixture
def posts(monkeypatch) -> list[tuple[str, dict, str | None]]:
    """Every gateway POST the cron tool proxy makes, answered with a fixed result."""
    sent: list[tuple[str, dict, str | None]] = []

    def fake_post(path, body=None, *, timeout=30, session_key=None):
        sent.append((path, body, session_key))
        name = body["name"]
        if name == "cron_pause" and body["arguments"]["job_id"] == "notmine1":
            return {"result": "Error: job not found: notmine1."}
        return {"result": f"{name} ok"}

    from kiro_crew import mcp_core

    monkeypatch.setattr(mcp_core, "_post", fake_post)
    return sent


def _as_script_cron(monkeypatch, job_id: str = "abcd1234") -> None:
    monkeypatch.setenv(CRON_SCRIPT_CHILD_ENV, "1")
    monkeypatch.setenv("KIROCREW_SESSION_KEY", f"cron:{job_id}")


def _run(line: str) -> int:
    from kiro_crew.cli_commands import _cron

    try:
        _cron(_parse(line))
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def test_a_script_cron_add_is_sent_as_its_own_cron_tool_call(
    home, posts, monkeypatch, capsys
) -> None:
    _as_script_cron(monkeypatch)
    CronService(base_dir=home).add_job(name="seed", message="go", every_secs=3600)
    before = (home / _CRONS_FILE).read_bytes()

    rc = _run('add made "hi" --every 3600 --command "true" --timeout 30 --folder Ops')

    assert rc == 0
    assert "cron_add ok" in capsys.readouterr().out
    [(path, body, key)] = posts
    assert path == "/api/crons/tools"
    assert key == "cron:abcd1234"
    assert body["name"] == "cron_add"
    args = body["arguments"]
    assert args["name"] == "made" and args["message"] == "hi"
    assert args["every"] == 3600 and args["command"] == "true"
    assert args["timeout"] == 30 and args["folder"] == "Ops"
    assert "script" not in args and "cron_expr" not in args
    assert (home / _CRONS_FILE).read_bytes() == before


@pytest.mark.parametrize(
    ("line", "tool", "arguments"),
    [
        ("pause j1", "cron_pause", {"job_id": "j1"}),
        ("resume j1", "cron_resume", {"job_id": "j1"}),
        ("remove j1", "cron_remove", {"job_id": "j1"}),
        ("update j1 --name n2 --every 600 --channel=", "cron_update", None),
    ],
)
def test_each_store_writing_verb_maps_to_its_tool(
    home, posts, monkeypatch, line, tool, arguments
) -> None:
    _as_script_cron(monkeypatch)

    assert _run(line) == 0

    [(_, body, _)] = posts
    assert body["name"] == tool
    if arguments is not None:
        assert body["arguments"] == arguments
    else:
        assert body["arguments"] == {"job_id": "j1", "name": "n2", "every": 600, "channel": ""}


def test_an_at_time_string_and_a_timestamp_map_to_their_own_fields(
    home, posts, monkeypatch
) -> None:
    _as_script_cron(monkeypatch)

    assert _run('add a "x" --at "tomorrow 9am"') == 0
    assert _run('add b "x" --at 1900000000') == 0

    assert posts[0][1]["arguments"]["at_time"] == "tomorrow 9am"
    assert posts[1][1]["arguments"]["at"] == 1900000000.0


def test_an_update_sends_its_clears_and_the_tool_spelling_of_default_approval(
    home, posts, monkeypatch
) -> None:
    _as_script_cron(monkeypatch)

    assert _run("update j1 --model= --folder= --agent= --timezone= --approval-mode default") == 0

    [(_, body, _)] = posts
    assert body["arguments"] == {
        "job_id": "j1",
        "model": "",
        "folder": "",
        "agent": "",
        "timezone": "",
        "approval_mode": "",
    }


def test_a_relative_script_is_sent_as_the_path_this_process_meant(
    home, posts, monkeypatch, tmp_path
) -> None:
    _as_script_cron(monkeypatch)
    monkeypatch.chdir(tmp_path)

    assert _run('add a "" --every 3600 --script child.py:run') == 0
    assert _run('add b "" --every 3600 --script "~/.kiro/crew/crons/c.py:run"') == 0

    assert posts[0][1]["arguments"]["script"] == f"{tmp_path / 'child.py'}:run"
    assert posts[1][1]["arguments"]["script"] == "~/.kiro/crew/crons/c.py:run"


def test_a_relative_script_keeps_its_dot_dot_for_the_gateway_to_judge(
    home, posts, monkeypatch, tmp_path
) -> None:
    _as_script_cron(monkeypatch)
    monkeypatch.chdir(tmp_path)

    assert _run('add a "" --every 3600 --script ../crons/x.py:run') == 0

    assert posts[0][1]["arguments"]["script"] == f"{os.path.join(tmp_path, '../crons/x.py')}:run"


def test_an_update_strips_padded_values_as_the_cli_does(home, posts, monkeypatch) -> None:
    _as_script_cron(monkeypatch)

    assert _run('update j1 --channel " C123 " --model " m1 "') == 0

    assert posts[0][1]["arguments"] == {"job_id": "j1", "channel": "C123", "model": "m1"}


def test_no_gateway_route_exits_one_and_never_writes_locally(
    home, posts, monkeypatch, capsys
) -> None:
    _as_script_cron(monkeypatch)
    monkeypatch.setattr("kiro_crew.mcp_cron._call_tool_via_gateway", lambda name, args: None)
    monkeypatch.setattr(
        "kiro_crew.mcp_cron._call_tool_locally",
        lambda name, args: pytest.fail("a script cron must not write the store locally"),
    )

    assert _run("pause j1") == 1

    assert "could not reach the gateway" in capsys.readouterr().err


def test_a_tool_error_exits_one_on_stderr(home, posts, monkeypatch, capsys) -> None:
    _as_script_cron(monkeypatch)

    assert _run("pause notmine1") == 1

    assert "job not found" in capsys.readouterr().err


@pytest.mark.parametrize(
    "line",
    [
        'add a "x" --every 3600 --command true --project-path /tmp',
        'add a "x" --every 3600 --command true --managed-by kit',
        "remove --managed-by kit",
        "update j1 --no-header",
        "update j1 --project-path=",
    ],
)
def test_a_flag_no_tool_takes_is_refused_before_anything_is_sent(
    home, posts, monkeypatch, capsys, line
) -> None:
    _as_script_cron(monkeypatch)

    assert _run(line) == 1

    assert "your own terminal" in capsys.readouterr().err
    assert posts == []


def test_adopt_stays_refused_for_a_script_cron(home, posts, monkeypatch, capsys) -> None:
    """No cron tool changes a job's owner."""
    _as_script_cron(monkeypatch)

    assert _run("adopt j1 --release") == 1

    assert "read-only" in capsys.readouterr().err
    assert posts == []


@pytest.mark.parametrize(
    ("session_key", "child_marker"),
    [
        ("dashboard:chat-1-1700000000", ""),
        # An agent cron's turn runs under ``cron:<id>`` too, but is no script child.
        ("cron:abcd1234", ""),
        # The marker alone names no job.
        ("dashboard:chat-1-1700000000", "1"),
        ("", "1"),
    ],
)
def test_a_sandboxed_agent_turn_is_still_refused(
    home, posts, monkeypatch, capsys, session_key, child_marker
) -> None:
    if session_key:
        monkeypatch.setenv("KIROCREW_SESSION_KEY", session_key)
    if child_marker:
        monkeypatch.setenv(CRON_SCRIPT_CHILD_ENV, child_marker)
    CronService(base_dir=home).add_job(name="seed", message="go", every_secs=3600)
    before = (home / _CRONS_FILE).read_bytes()

    assert _run('add made "hi" --every 3600 --command true') == 1

    assert "cannot run inside the agent sandbox" in capsys.readouterr().err
    assert posts == []
    assert (home / _CRONS_FILE).read_bytes() == before


def test_outside_the_sandbox_a_script_cron_env_writes_the_store_as_before(
    home, posts, monkeypatch
) -> None:
    """With no sandbox the store is writable, so the CLI keeps its own writer."""
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE")
    _as_script_cron(monkeypatch)

    # An agent job: a command job needs a POSIX shell, which Windows lacks.
    assert _run('add made "hi" --every 3600') == 0

    assert posts == []
    assert [j.name for j in CronService(base_dir=home).list_jobs()] == ["made"]
