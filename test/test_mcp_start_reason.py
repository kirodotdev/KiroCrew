"""A failed MCP start names its reason: the panel row says it, and the log, notices and
the row's "Ask the agent" prompt carry the technical step.

When Crew's launcher cannot start a server, it answers the engine's ``initialize`` with
an error that starts with the cause's id. The engine keeps that message as the status
entry's ``errorMessage``, and :mod:`kiro_crew.acp.mcp_start_reason` names the cause from
that text alone. These tests run the real launcher and read its answer as the engine's
MCP client gives it: the message alone (2.x) or after ``MCP error <code>: `` (1.x).
"""

from __future__ import annotations

import errno
import json
import logging
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from kas_agents_helpers import _spec

from kiro_crew import kas_env_shim
from kiro_crew.acp import mcp_start_reason
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.mcp_start_reason import (
    CANNOT_RUN,
    CLOSED_EARLY,
    LAUNCH_UNREADABLE,
    NO_SUCH_FILE,
    NOT_ON_PATH,
    StartFailure,
    StartReasons,
    record_sent_entries,
    sent_entries,
    start_failure,
)
from kiro_crew.acp.types import (
    EVENT_MCP_SERVER_INIT_FAILURE,
    METHOD_KAS_MCP_STATUS,
    JsonRpcMessage,
)
from kiro_crew.testing.wait import default_timeout

CLOSED = "MCP error -32000: Connection closed"
SECRET = "s3cret-start-reason-value"
SESSION = "dashboard_chat-start-reason-1"
MISSING = "tiny-mcp-start-reason-missing"
ALL_CASES = (NOT_ON_PATH, NO_SUCH_FILE, CANNOT_RUN, LAUNCH_UNREADABLE, CLOSED_EARLY)
BUTTON = "Select Ask the agent"
SRC = str(Path(kas_env_shim.__file__).resolve().parents[1])
DISCOVER = {"jsonrpc": "2.0", "id": 0, "method": "server/discover", "params": {}}
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}


@pytest.fixture
def home(tmp_path, monkeypatch):
    data_home = tmp_path / "crew-home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    return data_home


@pytest.fixture
def bin_dir(tmp_path):
    """A folder for servers, on no default PATH."""
    folder = tmp_path / "mcp-servers"
    folder.mkdir()
    return folder


def _script(folder: Path, name: str, body: str, mode: int = 0o700) -> Path:
    path = folder / name
    path.write_text(body)
    path.chmod(mode)
    return path


def _entry(command: str, path: str = "", own_path: bool = False) -> dict:
    """The entry the KAS projection sends for one agent-file server whose env stayed local.

    *path* is the PATH the launcher starts with, and the server's own with *own_path*."""
    env = {"TOKEN": SECRET, **({"PATH": path} if own_path else {})}
    spec = _spec(mcpServers={"tiny": {"command": command, "args": ["--flag", SECRET], "env": env}})
    entry = to_client_custom_agent("uno", spec, "p", session_key=SESSION)["mcpServers"]["tiny"]
    assert kas_env_shim.SHIM_MODULE in entry["args"], "the case needs the launcher path"
    return {**entry, "env": {**entry["env"], "PATH": path or os.devnull}}


def _drop_launch_files(home: Path) -> None:
    for snapshot in (home / "kas-mcp-launch").iterdir():
        snapshot.unlink()


def _launch(entry: dict, *requests: dict) -> tuple[int, list[dict]]:
    """Run the real launcher for *entry* as the engine does: its exit code and answers."""
    env = {**os.environ, "PYTHONPATH": SRC, **entry["env"]}
    lines = "".join(json.dumps(r) + "\n" for r in requests)
    done = subprocess.run(
        [entry["command"], *entry["args"]],
        input=lines.encode(),
        capture_output=True,
        env=env,
        timeout=default_timeout(),
    )
    return done.returncode, [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def _host_texts(entry: dict) -> list[str]:
    """The engine's ``errorMessage`` for one start of *entry*, as each client gives it."""
    _, answers = _launch(entry, DISCOVER, INITIALIZE)
    error = next((a["error"] for a in answers if a.get("id") == 1), None)
    if error is None:
        return ["Connection closed", CLOSED]
    return [error["message"], f"MCP error {error['code']}: {error['message']}"]


def _named(entry: dict) -> list[StartFailure | None]:
    return [start_failure(text) for text in _host_texts(entry)]


class TestLauncher:
    """Each case through the real launcher, read as both client generations read it."""

    def test_a_bare_command_not_on_the_path(self, home, bin_dir):
        assert _named(_entry(MISSING, str(bin_dir))) == [StartFailure(NOT_ON_PATH, MISSING)] * 2

    def test_a_command_path_that_does_not_exist(self, home, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)  # a short relative path: the temp root is never in it
        missing = os.path.join("gone", "tiny-mcp")
        assert _named(_entry(missing)) == [StartFailure(NO_SUCH_FILE, missing)] * 2

    @pytest.mark.skipif(os.name == "nt", reason="the execute bit is POSIX")
    def test_a_command_path_that_cannot_run(self, home, bin_dir, tmp_path, monkeypatch):
        _script(bin_dir, "tiny-mcp", "#!/bin/sh\n", 0o600)
        monkeypatch.chdir(tmp_path)
        plain = os.path.join(bin_dir.name, "tiny-mcp")
        assert _named(_entry(plain)) == [StartFailure(CANNOT_RUN, plain)] * 2

    def test_a_launch_file_it_cannot_read(self, home):
        entry = _entry(MISSING)
        _drop_launch_files(home)
        assert _named(entry) == [StartFailure(LAUNCH_UNREADABLE, "")] * 2

    @pytest.mark.skipif(os.name == "nt", reason="a #! line is POSIX")
    def test_a_found_script_whose_interpreter_is_gone_names_no_cause(self, home, bin_dir):
        # execve says ENOENT for the missing interpreter: never "not found".
        _script(bin_dir, "tiny-mcp", "#!/nonexistent/start-reason-interp\n")
        texts = _host_texts(_entry("tiny-mcp", str(bin_dir)))
        assert [start_failure(t) for t in texts] == [None, None]
        assert "kirocrew-start" not in texts[0] and "could not be started" in texts[0]

    @pytest.mark.skipif(os.name == "nt", reason="a #! line is POSIX")
    def test_a_server_that_starts_then_dies_stopped_before_it_answered(self, home, bin_dir):
        _script(bin_dir, "tiny-mcp", "#!/bin/sh\nexit 3\n")
        assert _named(_entry("tiny-mcp", str(bin_dir))) == [StartFailure(CLOSED_EARLY, "")] * 2

    def test_a_probe_gets_method_not_found_and_initialize_the_cause(self, home, bin_dir):
        code, answers = _launch(_entry(MISSING, str(bin_dir)), DISCOVER, INITIALIZE)
        assert code == 127
        assert answers[0] == {
            "jsonrpc": "2.0",
            "id": 0,
            "error": {"code": -32601, "message": "Method not found"},
        }
        assert answers[1]["error"]["code"] == -32000
        assert answers[1]["error"]["message"].startswith(
            f'[kirocrew-start:command-not-on-path] MCP server command "{MISSING}" could not be '
            "started: "
        )

    def test_a_refusal_that_read_the_launch_file_keeps_its_own_words(self, home, monkeypatch):
        entry = _entry(MISSING)
        monkeypatch.delenv("KIROCREW_HOME")
        texts = _host_texts({**entry, "env": {}})
        assert [start_failure(t) for t in texts] == [None, None]
        assert "was not told where Kiro Crew's data home is" in texts[0]

    def test_no_request_ends_as_before(self, home, bin_dir):
        assert _launch(_entry(MISSING, str(bin_dir))) == (127, [])
        entry = _entry(MISSING)
        _drop_launch_files(home)
        assert _launch(entry) == (kas_env_shim._EXIT_REFUSED, [])

    def test_the_answer_holds_no_env_value_or_server_argument(self, home, bin_dir):
        _, answers = _launch(_entry(MISSING, str(bin_dir)), INITIALIZE)
        assert answers and SECRET not in json.dumps(answers) and "--flag" not in json.dumps(answers)

    @pytest.mark.parametrize(
        "pasted",
        [
            f"TOKEN={SECRET} tiny-mcp",
            f"https://user:{SECRET}@example.invalid/mcp",
            f"https://example.invalid/mcp/{SECRET}",
            f"https://example.invalid:8443/mcp/{SECRET}",
            f"--token={SECRET}",
            f"-t{SECRET}",
            f"/opt/{SECRET} dir/tiny-mcp",
            f"{SECRET}@host",
        ],
    )
    def test_a_command_field_with_a_token_is_never_named(self, home, bin_dir, caplog, pasted):
        entry = _entry(pasted, str(bin_dir))
        done = subprocess.run(
            [entry["command"], *entry["args"]],
            input=(json.dumps(INITIALIZE) + "\n").encode(),
            capture_output=True,
            env={**os.environ, "PYTHONPATH": SRC, **entry["env"]},
            timeout=default_timeout(),
        )
        assert done.returncode == 127 and b"could not be started" in done.stderr
        assert b"kirocrew-start" in done.stdout
        assert SECRET.encode() not in done.stdout + done.stderr
        report = _report(entry)
        with caplog.at_level(logging.DEBUG):
            for text in _host_texts(entry):
                report.record_frame(_status("tiny", text), owned=True)
        assert SECRET not in json.dumps(report.payload()) + report.problem_summary()
        assert SECRET not in caplog.text

    @pytest.mark.parametrize(
        ("command", "named"),
        [
            ("npx", True),
            ("uvx", True),
            ("./run.sh", True),
            ("/usr/local/bin/node", True),
            ("C:\\tools\\x.exe", True),
            ("~/bin/tiny-mcp_2+x", True),
            (f"https://example.invalid/mcp/{SECRET}", False),
            (f"https://example.invalid:8443/mcp/{SECRET}", False),
            (f"example.invalid:8443/{SECRET}", False),
            (f"TOKEN={SECRET}", False),
            ("user@host", False),
            ("tiny-mcp --flag", False),
            ("//host/x", False),
            ("\\\\host\\share//x", False),
            ("-c", False),
            (f"u:{SECRET}", False),
            ("tiny?key=v", False),
            ('"tiny"', False),
            ("", False),
        ],
    )
    def test_only_one_plain_shape_of_command_is_named(self, command, named):
        assert kas_env_shim._nameable(command) is named

    def test_a_server_that_sets_its_own_path_keeps_the_engines_text(self, home, bin_dir):
        texts = _host_texts(_entry(MISSING, str(bin_dir), own_path=True))
        assert [start_failure(t) for t in texts] == [None, None]
        assert f'command "{MISSING}" could not be started' in texts[0]

    def test_a_windows_launch_that_finds_nothing_names_not_on_path(self, monkeypatch, tmp_path):
        said = []
        monkeypatch.setattr(kas_env_shim.os, "name", "nt")
        monkeypatch.setattr(
            kas_env_shim, "windows_child_resolution", lambda *_a: (None, kas_env_shim.VIA_NOT_FOUND)
        )
        monkeypatch.setattr(kas_env_shim.shutil, "which", lambda *_a, **_k: None)
        monkeypatch.setattr(kas_env_shim, "_answer_initialize", lambda *a: said.append(a))
        with pytest.raises(SystemExit) as exc:
            kas_env_shim._spawn_child(["server-bin"], {"PATH": str(tmp_path)})
        assert exc.value.code == 127
        assert said == [
            (
                kas_env_shim.NOT_ON_PATH,
                'MCP server command "server-bin" could not be started: not found on its PATH',
            )
        ]

    def test_a_windows_launch_never_names_a_command_with_a_token(self, monkeypatch, capsys):
        said = []
        monkeypatch.setattr(kas_env_shim.os, "name", "nt")
        pasted = f"C:\\tools\\{SECRET}\\x.exe --key={SECRET}"
        monkeypatch.setattr(
            kas_env_shim, "windows_child_resolution", lambda *_a: (None, kas_env_shim.VIA_GIVEN)
        )
        monkeypatch.setattr(kas_env_shim, "_answer_initialize", lambda *a: said.append(a))
        with pytest.raises(SystemExit):
            kas_env_shim._spawn_child([pasted], {"PATH": ""})
        assert said and SECRET not in repr(said) + capsys.readouterr().err

    def test_a_windows_line_never_names_a_folder_of_the_servers_own_path(self, monkeypatch, capsys):
        found = f"C:\\k\\{SECRET} x\\bin\\npx.cmd"
        monkeypatch.setattr(kas_env_shim.os, "name", "nt")
        monkeypatch.setattr(
            kas_env_shim, "windows_child_resolution", lambda *_a: (found, "path[0]")
        )
        monkeypatch.setattr(kas_env_shim, "windows_bind_children_to_self", lambda: None)
        monkeypatch.setattr(kas_env_shim, "_answer_initialize", lambda *a: None)

        def _no_start(*_a, **_k):
            raise OSError(errno.EACCES, "denied")

        monkeypatch.setattr(kas_env_shim.subprocess, "Popen", _no_start)
        with pytest.raises(SystemExit):
            kas_env_shim._spawn_child(["npx"], {"PATH": f"C:\\k\\{SECRET} x\\bin"}, True)
        err = capsys.readouterr().err
        assert "command=npx" in err and SECRET not in err

    @pytest.mark.skipif(os.name == "nt", reason="the execute bit is POSIX")
    @pytest.mark.parametrize(
        ("err", "mode", "case"),
        [
            (errno.ENOENT, None, kas_env_shim.NO_SUCH_FILE),
            (errno.ENOENT, "link", ""),  # a link to nothing is there
            (errno.ENOENT, 0o700, ""),
            (errno.EACCES, 0o600, kas_env_shim.CANNOT_RUN),
            (errno.EACCES, 0o700, ""),  # a noexec mount, say: chmod would not help
            (errno.EACCES, None, ""),
            (errno.ENOEXEC, 0o700, ""),
        ],
    )
    def test_only_a_cause_it_is_sure_of_gets_an_id(self, tmp_path, err, mode, case):
        path = tmp_path / "tiny-mcp"
        if mode == "link":
            path.symlink_to(tmp_path / "gone")
        elif mode is not None:
            path.write_text("x")
            path.chmod(mode)
        got = kas_env_shim._start_case(str(path), OSError(err, os.strerror(err)), {"PATH": ""})
        assert got == case


class TestText:
    """The cause comes from the engine's text alone."""

    def test_a_known_id_with_its_command(self):
        text = '[kirocrew-start:file-missing] MCP server command "/a b/s\\"x" could not be started'
        assert start_failure(text) == StartFailure(NO_SUCH_FILE, '/a b/s"x')
        assert start_failure(f"MCP error -32000: {text}") == StartFailure(NO_SUCH_FILE, '/a b/s"x')

    def test_an_unknown_id_keeps_the_engines_text(self):
        assert start_failure('[kirocrew-start:brand-new] MCP server command "x" failed') is None

    def test_a_command_case_without_its_command_keeps_the_engines_text(self):
        assert start_failure("[kirocrew-start:command-not-on-path] could not be started") is None

    def test_a_closed_pipe_stopped_before_it_answered(self):
        assert start_failure("Connection closed") == StartFailure(CLOSED_EARLY, "")
        assert start_failure(CLOSED) == StartFailure(CLOSED_EARLY, "")

    def test_a_tag_a_server_quotes_later_in_its_own_error_is_kept(self):
        text = 'proxy failed: [kirocrew-start:file-missing] MCP server command "/x" could not'
        assert start_failure(text) is None

    def test_any_other_text_is_kept(self):
        assert start_failure("MCP error -32001: Request timed out") is None


class TestCopy:
    def test_the_row_texts_are_the_ruled_ones(self):
        rows = [case.row.format(command="my-server") for case in ALL_CASES]
        assert rows == [
            "Kiro Crew could not find the command my-server. Select Ask the agent to locate it.",
            "the file my-server does not exist. Select Ask the agent to correct the path.",
            "the file my-server is not allowed to run. Select Ask the agent to fix it.",
            "Kiro Crew could not read its launch file. Start a new chat.",
            "the server stopped before it answered. Select Ask the agent to find out why.",
        ]

    def test_the_stopped_early_hint_asks_for_the_whole_command(self):
        assert CLOSED_EARLY.hint.endswith(
            "was not kept. Run the server's configured command, with its arguments, in a "
            "terminal to read its error."
        )

    def test_each_row_is_two_sentences(self):
        for case in ALL_CASES:
            text = case.row.format(command="tiny-mcp")
            assert text.endswith(".") and text.count(". ") == 1, text

    def test_no_hint_points_at_a_button(self):
        for case in ALL_CASES:
            assert BUTTON not in case.hint, case.id

    def test_a_long_command_is_cut_before_it_goes_into_a_sentence(self):
        long = "/" + "very-long-folder/" * 40 + "tiny-mcp"
        hint = StartFailure(NO_SUCH_FILE, long).hint
        assert len(hint) < len(NO_SUCH_FILE.hint) + 160
        assert hint.endswith("Correct the command path in the agent file, then start a new chat.")
        assert "tiny-mcp" in hint


def _status(name: str, error: str, status: str = "failed") -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS,
        params={"servers": [{"name": name, "status": status, "errorMessage": error}]},
    )


def _logged(caplog) -> list[str]:
    """This module's own log lines: the capture also holds what other loggers propagate."""
    return [r.getMessage() for r in caplog.records if r.name == mcp_start_reason.__name__]


def _report(entry: dict) -> McpSessionReport:
    report = McpSessionReport()
    report.begin_session([])
    record_sent_entries(report, [{"id": "uno", "mcpServers": {"tiny": entry}}], "uno", [])
    return report


def _panel(report: McpSessionReport) -> dict:
    """What the MCP panel reads of *report*."""
    reasons = report.start_failure_reason
    return reasons.panel(report.payload()) if reasons is not None else report.payload()


def _shaped(reasons: StartReasons, failures: dict) -> dict:
    out = {"failures": dict(failures)}
    reasons.shape(out)
    return out


class TestReport:
    def test_a_named_cause_reaches_the_row_prompt_log_and_summary(self, home, bin_dir, caplog):
        entry = _entry(MISSING, str(bin_dir))
        failure = StartFailure(NOT_ON_PATH, MISSING)
        report = _report(entry)
        with caplog.at_level(logging.WARNING, logger=mcp_start_reason.__name__):
            assert report.record_frame(_status("tiny", _host_texts(entry)[0]), owned=True)
        payload, summary = _panel(report), report.problem_summary()
        assert payload["failures"] == {"tiny": failure.row}
        assert report.payload()["failures"] == {"tiny": failure.hint}
        assert "failure_details" not in report.payload()
        assert payload["failure_details"]["tiny"] == (
            f"Case: command-not-on-path. Server: tiny. Command as written: {MISSING}. "
            f"What to do: {failure.hint}"
        )
        # Everything but the panel gets the hint, never the row's button text.
        assert failure.hint in summary and BUTTON not in summary
        assert _logged(caplog) == [
            f"MCP server 'tiny' failed to start in this session: {failure.hint}"
        ]
        assert SECRET not in " ".join(_logged(caplog)) + str(payload) + summary

    def test_the_same_frame_twice_keeps_the_cause_and_logs_once(self, home, bin_dir, caplog):
        entry = _entry(MISSING, str(bin_dir))
        text = _host_texts(entry)[1]
        report = _report(entry)
        with caplog.at_level(logging.WARNING, logger=mcp_start_reason.__name__):
            report.record_frame(_status("tiny", text), owned=True)
            first = _panel(report)
            report.record_frame(_status("tiny", text), owned=True)
            again = _panel(report)
            report.record_frame(_status("tiny", "a later host error"), owned=True)
            report.record_frame(_status("tiny", text), owned=True)
        assert again["failures"] == first["failures"]
        assert first["failures"] == {"tiny": NOT_ON_PATH.row.format(command=MISSING)}
        assert len(_logged(caplog)) == 2, "once per failure, and again after another error"

    def test_two_starts_with_different_causes_each_show_their_own(
        self, home, bin_dir, tmp_path, monkeypatch
    ):
        entry = _entry(MISSING, str(bin_dir))
        report = _report(entry)
        report.record_frame(_status("tiny", _host_texts(entry)[0]), owned=True)
        monkeypatch.chdir(tmp_path)  # a short relative path: no temp root is ever cut
        missing = os.path.join("gone", "tiny-mcp")
        report.record_frame(_status("tiny", _host_texts(_entry(missing))[0]), owned=True)
        assert _panel(report)["failures"] == {"tiny": NO_SUCH_FILE.row.format(command=missing)}

    def test_a_reason_the_host_replaced_loses_its_row_and_detail(self, home, bin_dir):
        entry = _entry(MISSING, str(bin_dir))
        report = _report(entry)
        report.record_frame(_status("tiny", _host_texts(entry)[0]), owned=True)
        report.record_frame(_status("tiny", "a later host error"), owned=True)
        payload = _panel(report)
        assert payload["failures"] == {"tiny": "a later host error"}
        assert "failure_details" not in payload
        assert _shaped(report.start_failure_reason, {"tiny": "x"}) == {"failures": {"tiny": "x"}}

    def test_a_command_the_report_cut_keeps_the_engines_text(self, home, tmp_path, monkeypatch):
        # The report keeps 240 characters of a host error: a cut command is no cause.
        monkeypatch.chdir(tmp_path)  # relative, so the length is the test's own
        long = os.path.join(*["very-long-folder"] * 12, "tiny-mcp")
        entry = _entry(long)
        report = _report(entry)
        report.record_frame(_status("tiny", _host_texts(entry)[1]), owned=True)
        assert report.payload()["failures"]["tiny"].startswith("MCP error -32000: [kirocrew-start")

    def test_a_server_that_was_ready_then_closed_keeps_the_host_text(self, home, bin_dir):
        report = _report(_entry(MISSING, str(bin_dir)))
        report.record_frame(_status("tiny", "", "connected"), owned=True)
        report.record_frame(_status("tiny", CLOSED), owned=True)
        report.record_frame(_status("tiny", CLOSED), owned=True)
        assert report.payload()["failures"] == {"tiny": CLOSED}

    def test_crews_own_prune_reason_is_never_named(self, home, bin_dir):
        report = _report(_entry(MISSING, str(bin_dir)))
        report.record_pruned("tiny", "Connection closed")
        assert report.payload()["failures"] == {"tiny": "Connection closed"}

    def test_an_unknown_id_shows_the_engines_text(self, home, bin_dir):
        text = '[kirocrew-start:brand-new] MCP server command "x" could not be started'
        report = _report(_entry(MISSING, str(bin_dir)))
        report.record_frame(_status("tiny", text), owned=True)
        assert report.payload()["failures"] == {"tiny": text}

    def test_a_server_not_through_the_launcher_keeps_the_host_text(self):
        tagged = '[kirocrew-start:file-missing] MCP server command "/x" could not be started'
        report = McpSessionReport()
        report.begin_session([])
        plain = {"command": "tiny-mcp", "args": []}
        record_sent_entries(report, [{"id": "uno", "mcpServers": {"tiny": plain}}], "uno", [])
        report.record_frame(_status("tiny", tagged), owned=True)
        report.record_frame(_status("other", CLOSED), owned=True)
        payload = _panel(report)
        assert payload["failures"] == {"tiny": tagged, "other": CLOSED}
        assert "failure_details" not in payload

    def test_a_launch_crew_never_wrote_keeps_the_host_text(self, home, bin_dir):
        entry = _entry(MISSING, str(bin_dir))
        at = entry["args"].index("--version") + 1
        unwritten = {**entry, "args": [*entry["args"][:at], "unwritten"]}
        report = _report(unwritten)
        report.record_frame(_status("tiny", CLOSED), owned=True)
        assert report.payload()["failures"] == {"tiny": CLOSED}

    def test_a_host_event_is_named_and_crews_own_drop_is_not(self, home, bin_dir):
        report = _report(_entry(MISSING, str(bin_dir)))
        report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, "tiny", CLOSED)
        named = _panel(report)["failures"]["tiny"]
        report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, "tiny", CLOSED, from_host=False)
        assert (named, _panel(report)["failures"]["tiny"]) == (CLOSED_EARLY.row, CLOSED)

    def test_a_report_without_entries_is_unchanged(self):
        report = McpSessionReport()
        report.begin_session([])
        report.record_frame(_status("tiny", CLOSED), owned=True)
        payload = _panel(report)
        assert payload["failures"] == {"tiny": CLOSED}
        assert "failure_details" not in payload


@pytest.fixture
def named(home, bin_dir) -> tuple[McpSessionReport, StartFailure]:
    """A report whose server ``tiny`` failed for a cause Kiro Crew named."""
    entry = _entry(MISSING, str(bin_dir))
    report = _report(entry)
    report.record_frame(_status("tiny", _host_texts(entry)[0]), owned=True)
    return report, StartFailure(NOT_ON_PATH, MISSING)


def _published(report: McpSessionReport) -> tuple[Any, Any]:
    """A chat slot after its session published *report*, and the state that broadcast it."""
    from kiro_crew.dashboard.chat_turn.mcp_session import _publish_session_mcp_report
    from kiro_crew.dashboard.state import _ChatSlot

    slot, state, provider = _ChatSlot("s1"), MagicMock(), MagicMock()
    provider.mcp_session_report.return_value = report
    _publish_session_mcp_report(state, slot, provider)
    return slot, state


class TestReaders:
    """Only the MCP panel reads the row text and ``failure_details``; every other
    reader of the report, or of the slot's stored copy, gets the hint."""

    def test_the_panel_read_gets_the_row_and_the_detail(self, named):
        report, failure = named
        slot, state = _published(report)
        shown = slot.to_dict()["mcp_report"]
        assert shown["failures"] == {"tiny": failure.row}
        assert set(shown["failure_details"]) == {"tiny"}
        state.broadcast_ws.assert_called_once_with(
            "mcp_report_update", {"slot": "s1", "mcp_report": shown}
        )
        stored = slot.mcp_report_payload()
        assert stored["failures"] == {"tiny": failure.hint}
        assert "failure_details" not in stored

    def test_mcp_command_shows_the_hint_and_no_button(self, named):
        from kiro_crew.dashboard.kas_local_commands import _inspect_mcp_text

        report, failure = named
        text, _ = _inspect_mcp_text(_published(report)[0])
        assert failure.hint in text, text
        assert "Select " not in text

    def test_the_sign_in_banner_reads_the_hint(self, named, monkeypatch):
        from kiro_crew.dashboard import chat_runner

        seen: list[str] = []
        monkeypatch.setattr(
            chat_runner, "_mark_mcp_oauth_completed", lambda *_a, error="", **_k: seen.append(error)
        )
        report, failure = named
        _published(report)
        assert seen == [failure.hint]

    def _reasons_read(self, monkeypatch, report: Any) -> list[Any]:
        """The reasons ``session_unusable`` reads from *report*."""
        from kiro_crew.agent_sdk.drivers import acp as drivers_acp
        from kiro_crew.mate_capability_catalog import session_unusable

        seen: list[Any] = []
        monkeypatch.setattr(drivers_acp, "is_recoverable_auth_failure", seen.append)
        session_unusable(report)
        return seen

    def test_a_worker_report_reads_the_hint(self, named, monkeypatch):
        # mate_thread_wakes records the slot's stored copy for the crewmate's thread.
        report, failure = named
        slot, _ = _published(report)
        assert self._reasons_read(monkeypatch, slot.mcp_report_payload()) == [failure.hint]

    def test_a_cron_worker_report_reads_the_hint(self, named, monkeypatch):
        from kiro_crew.dashboard.mate_thread_wakes import provider_mcp_payload

        report, failure = named
        payload = provider_mcp_payload(SimpleNamespace(mcp_session_report=lambda: report))
        assert self._reasons_read(monkeypatch, payload) == [failure.hint]

    def test_the_dispatch_capabilities_read_the_hint(self, named, monkeypatch):
        from kiro_crew.dashboard.crewmate_dispatch_capabilities import current_report

        report, failure = named
        slot, _ = _published(report)
        payload = current_report(SimpleNamespace(), slot)
        assert self._reasons_read(monkeypatch, payload) == [failure.hint]

    def test_the_mint_consent_check_reads_the_hint(self, named, monkeypatch):
        from kiro_crew.connections import mint

        report, failure = named
        monkeypatch.setattr(mint, "_DECLINED", re.compile(re.escape(failure.hint)))
        monkeypatch.setattr(mint, "mcp_server_alias", lambda slug: slug)
        assert mint.consent_declined(report, "tiny")

    def test_the_kas_mint_refusal_check_reads_the_hint(self, named, monkeypatch):
        from kiro_crew.connections import mint_kas

        report, failure = named
        monkeypatch.setattr(mint_kas, "_ENGINE_REFUSAL", failure.hint)
        process = mint_kas._KasMintProcess(None)
        process.handle = SimpleNamespace(mcp_session_report=lambda: report)
        assert process.sign_in_refused("tiny")

    def test_the_provider_start_notice_reads_the_hint(self, named, monkeypatch):
        from kiro_crew import kas_registry_loopback
        from kiro_crew.acp import kas_withheld_notice
        from kiro_crew.providers.acp import AcpProvider

        seen: list[Any] = []
        monkeypatch.setattr(kas_registry_loopback, "harness_marks_pointers", lambda _h: True)
        monkeypatch.setattr(
            kas_withheld_notice,
            "started_without_own_notice",
            lambda failures, _shown="": seen.append(dict(failures)) or "",
        )
        report, failure = named
        client = SimpleNamespace(kas_withheld_credentials_notice="", _runtime=None)
        provider = SimpleNamespace(_client=client, mcp_session_report=lambda: report)
        AcpProvider.withheld_credentials_notice.fget(provider)
        assert seen == [{"tiny": failure.hint}]


class TestSentEntries:
    def test_the_array_wins_over_the_block_and_other_agents_are_left_out(self):
        block = {"a": {"command": "from-block"}, "b": {"command": "b"}}
        batch = [
            {"id": "uno", "mcpServers": block},
            {"id": "other", "mcpServers": {"c": {"command": "c"}}},
        ]
        wire = [{"name": "a", "command": "from-array"}, {"command": "nameless"}]
        found = sent_entries(batch, "uno", wire)
        assert found == {"a": {"name": "a", "command": "from-array"}, "b": {"command": "b"}}

    def test_malformed_input_gives_nothing(self):
        assert sent_entries(None, "uno", None) == {}
        assert sent_entries([{"id": "uno", "mcpServers": []}], "uno", [1, "x"]) == {}


def test_the_capture_page_shows_the_lines_the_backend_sends():
    # website/capture/mcp-start-reason-62458.tsx copies these texts: a change here
    # must change the frames too.
    page = Path(__file__).resolve().parents[1] / "website/capture/mcp-start-reason-62458.tsx"
    text = page.read_text(encoding="utf-8")
    absolute = "/Users/me/tools/my-server"
    for failure in (
        StartFailure(NOT_ON_PATH, "my-server"),
        StartFailure(NO_SUCH_FILE, absolute),
        StartFailure(CANNOT_RUN, absolute),
        StartFailure(LAUNCH_UNREADABLE, ""),
        StartFailure(CLOSED_EARLY, ""),
    ):
        assert f"'{failure.row}'" in text, failure.row
