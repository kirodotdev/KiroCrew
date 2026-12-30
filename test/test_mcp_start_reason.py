"""A failed MCP start names its reason, on the status row and in the log (#62458).

The engine reports a server that Crew's launcher could not start as ``MCP error
-32000: Connection closed``. :mod:`kiro_crew.acp.mcp_start_reason` checks the launch
itself against the entry the session sent. The row then says what happened and points
at its own "Ask the agent" button; the log and that button's prompt carry the case, the
command as written and the technical step.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

import pytest
from kas_agents_helpers import _spec

from kiro_crew.acp import kas_env_launch, mcp_start_reason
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
from kiro_crew.kas_env_shim import BRIDGE_LEAF

CLOSED = "MCP error -32000: Connection closed"
SECRET = "s3cret-62458-value"
SESSION = "dashboard_chat-62458-1"
ALL_CASES = (NOT_ON_PATH, NO_SUCH_FILE, CANNOT_RUN, LAUNCH_UNREADABLE, CLOSED_EARLY)
BUTTON = "Select Ask the agent"


@pytest.fixture
def home(tmp_path, monkeypatch):
    data_home = tmp_path / "crew-home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    return data_home


@pytest.fixture
def bin_dir(tmp_path):
    """A folder holding one runnable server, ``tiny-mcp``, on no default PATH."""
    folder = tmp_path / "mcp-servers"
    folder.mkdir()
    server = folder / ("tiny-mcp.cmd" if os.name == "nt" else "tiny-mcp")
    server.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\nexit 0\n")
    server.chmod(server.stat().st_mode | stat.S_IXUSR)
    return folder


def _launcher_entry(command: str, path: str = "") -> dict:
    """The entry the KAS projection sends for one agent-file server whose env stayed local."""
    env = {"TOKEN": SECRET, **({"PATH": path} if path else {})}
    spec = _spec(mcpServers={"tiny": {"command": command, "args": ["--flag", SECRET], "env": env}})
    entry = to_client_custom_agent("uno", spec, "p", session_key=SESSION)["mcpServers"]["tiny"]
    assert "kiro_crew.kas_env_shim" in entry["args"], "the case needs the launcher path"
    return entry


def _not_executable(tmp_path: Path) -> str:
    plain = tmp_path / "tiny-mcp"
    plain.write_text("#!/bin/sh\n")
    plain.chmod(0o600)
    return str(plain)


class TestCause:
    def test_a_bare_command_not_on_the_path(self, home):
        entry = _launcher_entry("tiny-mcp-62458-missing")
        assert start_failure(entry, CLOSED) == StartFailure(NOT_ON_PATH, "tiny-mcp-62458-missing")

    def test_a_bare_command_its_path_finds_reads_as_closed_early(self, home, bin_dir):
        entry = _launcher_entry("tiny-mcp", path=str(bin_dir))
        assert start_failure(entry, CLOSED) == StartFailure(CLOSED_EARLY, "tiny-mcp")

    def test_a_found_command_keeps_any_other_host_error(self, home, bin_dir):
        entry = _launcher_entry("tiny-mcp", path=str(bin_dir))
        assert start_failure(entry, "MCP error -32001: Request timed out") is None

    def test_an_absolute_command_that_does_not_exist(self, home, tmp_path):
        missing = str(tmp_path / "gone" / "tiny-mcp")
        assert start_failure(_launcher_entry(missing), CLOSED) == StartFailure(
            NO_SUCH_FILE, missing
        )

    @pytest.mark.skipif(os.name == "nt", reason="the execute bit is POSIX")
    def test_an_absolute_command_that_cannot_run(self, home, tmp_path):
        plain = _not_executable(tmp_path)
        assert start_failure(_launcher_entry(plain), CLOSED) == StartFailure(CANNOT_RUN, plain)

    def test_a_launch_file_that_is_gone(self, home):
        entry = _launcher_entry("tiny-mcp-62458-missing")
        for snapshot in (home / "kas-mcp-launch").iterdir():
            snapshot.unlink()
        assert start_failure(entry, CLOSED) == StartFailure(LAUNCH_UNREADABLE, "")

    def test_a_plain_entry_is_judged_by_its_own_command(self, bin_dir):
        entry = {
            "command": "tiny-mcp",
            "args": [],
            "env": [{"name": "PATH", "value": str(bin_dir)}],
        }
        assert start_failure(entry, CLOSED) == StartFailure(CLOSED_EARLY, "tiny-mcp")
        entry["command"] = "tiny-mcp-62458-missing"
        assert start_failure(entry, CLOSED) == StartFailure(NOT_ON_PATH, "tiny-mcp-62458-missing")

    def test_only_a_closed_pipe_is_explained(self, home):
        entry = _launcher_entry("tiny-mcp-62458-missing")
        assert start_failure(entry, "MCP error -32001: Request timed out") is None

    def test_a_connection_bridge_keeps_the_host_error(self, home):
        # A bridge's snapshot sits in the bridge leaf, which launched_from does not read.
        entry = _launcher_entry("tiny-mcp-62458-missing")
        bridges = home / BRIDGE_LEAF
        bridges.mkdir(mode=0o700, exist_ok=True)
        for snapshot in (home / "kas-mcp-launch").iterdir():
            snapshot.rename(bridges / snapshot.name)
        assert start_failure(entry, CLOSED) is None

    def test_a_launch_crew_never_wrote_keeps_the_host_error(self, home):
        # A refused write (or a full bridge table) carries the "unwritten" version.
        entry = _launcher_entry("tiny-mcp-62458-missing")
        args = entry["args"]
        args[args.index("--version") + 1] = kas_env_launch.UNWRITTEN_VERSION
        assert start_failure(entry, CLOSED) is None

    @pytest.mark.skipif(os.name == "nt", reason="the execute bit is POSIX")
    def test_an_absolute_folder_keeps_the_host_error(self, home, tmp_path):
        assert start_failure(_launcher_entry(str(tmp_path)), CLOSED) is None

    @pytest.mark.skipif(os.name == "nt", reason="the launcher's Windows search differs")
    def test_a_path_the_snapshot_sets_is_the_only_one_searched(self, home, tmp_path):
        # The launcher runs on exactly that PATH: no built-in folder is added to it.
        empty = tmp_path / "empty"
        empty.mkdir()
        entry = _launcher_entry("sh", path=str(empty))
        assert start_failure(entry, CLOSED) == StartFailure(NOT_ON_PATH, "sh")

    def test_a_command_written_with_spaces_keeps_the_host_error(self, home):
        entry = _launcher_entry(f"tiny-mcp-62458-missing --token {SECRET}")
        assert start_failure(entry, CLOSED) is None

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
    def test_a_broken_symlink_does_not_exist(self, home, tmp_path):
        link = tmp_path / "tiny-mcp"
        link.symlink_to(tmp_path / "gone")
        entry = _launcher_entry(str(link))
        assert start_failure(entry, CLOSED) == StartFailure(NO_SUCH_FILE, str(link))

    def test_entries_it_cannot_judge_keep_the_host_error(self):
        assert start_failure(None, CLOSED) is None
        assert start_failure({"url": "https://example.invalid/mcp"}, CLOSED) is None
        assert start_failure({"command": "bin/tiny-mcp", "args": []}, CLOSED) is None
        assert start_failure({"args": []}, CLOSED) is None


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

    def test_each_row_is_two_sentences(self):
        for case in ALL_CASES:
            text = case.row.format(command="tiny-mcp")
            assert text.endswith(".") and text.count(". ") == 1, text

    def test_no_hint_points_at_a_button(self):
        # The hint goes to the log, which has no button.
        for case in ALL_CASES:
            assert BUTTON not in case.hint, case.id


def _named(entry: dict, host_error: str = CLOSED) -> tuple[str, str]:
    """(row, detail) for one failed start of server ``tiny`` with *entry*."""
    reasons = StartReasons({"tiny": entry})
    row = reasons("tiny", host_error)
    return row, reasons.details({"tiny": row}).get("tiny", "")


class TestPrompt:
    """The row's "Ask the agent" prompt can do the step: case, command and hint, nothing else."""

    def _check(self, detail: str, case_id: str, command: str, *steps: str) -> None:
        assert f"Case: {case_id}." in detail
        assert f"Command as written: {command}." in detail
        for step in steps:
            assert step in detail, step
        assert SECRET not in detail and "--flag" not in detail and "TOKEN" not in detail
        assert BUTTON not in detail

    def test_not_on_path(self, home):
        row, detail = _named(_launcher_entry("tiny-mcp-62458-missing"))
        assert row == NOT_ON_PATH.row.format(command="tiny-mcp-62458-missing")
        self._check(
            detail,
            "command-not-on-path",
            "tiny-mcp-62458-missing",
            "mcp.extra_path_dirs",
            "config.json",
            "restart Kiro Crew",
        )

    def test_missing_file(self, home, tmp_path):
        missing = str(tmp_path / "gone" / "tiny-mcp")
        row, detail = _named(_launcher_entry(missing))
        assert row == NO_SUCH_FILE.row.format(command=missing)
        self._check(detail, "file-missing", missing, "Correct the command path in the agent file")

    @pytest.mark.skipif(os.name == "nt", reason="the execute bit is POSIX")
    def test_not_executable(self, home, tmp_path):
        plain = _not_executable(tmp_path)
        row, detail = _named(_launcher_entry(plain))
        assert row == CANNOT_RUN.row.format(command=plain)
        self._check(detail, "file-not-executable", plain, "executable bit", "chmod +x")

    def test_launch_file_gone(self, home):
        entry = _launcher_entry("tiny-mcp-62458-missing")
        for snapshot in (home / "kas-mcp-launch").iterdir():
            snapshot.unlink()
        row, detail = _named(entry)
        assert row == LAUNCH_UNREADABLE.row
        self._check(detail, "launch-file-unreadable", "(none)", "Start a new chat")

    def test_stopped_early(self, home, bin_dir):
        row, detail = _named(_launcher_entry("tiny-mcp", path=str(bin_dir)))
        assert row == CLOSED_EARLY.row
        self._check(
            detail,
            "stopped-before-answer",
            "tiny-mcp",
            "error output was not kept",
            "Run tiny-mcp in a terminal to read its error",
        )

    def test_the_host_text_gets_no_detail(self, home, bin_dir):
        timeout = "MCP error -32001: Request timed out"
        assert _named(_launcher_entry("tiny-mcp", path=str(bin_dir)), timeout) == (timeout, "")

    def test_a_row_the_host_replaced_loses_its_detail(self, home):
        reasons = StartReasons({"tiny": _launcher_entry("tiny-mcp-62458-missing")})
        reasons("tiny", CLOSED)
        assert reasons.details({"tiny": "a later host error"}) == {}
        assert reasons.details({}) == {}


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


def _status(name: str, error: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS,
        params={"servers": [{"name": name, "status": "failed", "errorMessage": error}]},
    )


class TestReport:
    def test_the_row_the_detail_and_one_log_line_with_the_hint(self, home, caplog):
        report = McpSessionReport()
        report.begin_session([])
        batch = [{"id": "uno", "mcpServers": {"tiny": _launcher_entry("tiny-mcp-62458-missing")}}]
        record_sent_entries(report, batch, "uno", [])
        failure = StartFailure(NOT_ON_PATH, "tiny-mcp-62458-missing")
        with caplog.at_level(logging.WARNING, logger=mcp_start_reason.__name__):
            assert report.record_frame(_status("tiny", CLOSED), owned=True)
            report.record_frame(_status("tiny", CLOSED), owned=True)
        payload = report.payload()
        assert payload["failures"] == {"tiny": failure.row}
        assert payload["failure_details"]["tiny"].endswith(f"What to do: {failure.hint}")
        logged = [r.getMessage() for r in caplog.records]
        assert logged == [f"MCP server 'tiny' failed to start in this session: {failure.hint}"]
        assert SECRET not in " ".join(logged) + str(payload)

    def test_a_server_it_has_no_entry_for_keeps_the_host_text_and_is_logged(self, caplog):
        report = McpSessionReport()
        report.begin_session([])
        record_sent_entries(report, [], "uno", [])
        with caplog.at_level(logging.WARNING, logger=mcp_start_reason.__name__):
            report.record_frame(_status("other", "spawn other ENOENT"), owned=True)
        payload = report.payload()
        assert payload["failures"] == {"other": "spawn other ENOENT"}
        assert "failure_details" not in payload
        assert [r.getMessage() for r in caplog.records] == [
            "MCP server 'other' failed to start in this session: spawn other ENOENT"
        ]

    def test_a_check_that_raises_keeps_the_host_text(self, monkeypatch):
        def boom(entry, error):
            raise OSError("stat failed")

        monkeypatch.setattr(mcp_start_reason, "start_failure", boom)
        explain = StartReasons({"tiny": {"command": "x"}})
        assert explain("tiny", CLOSED) == CLOSED
        assert explain.details({"tiny": CLOSED}) == {}

    def test_past_the_cache_cap_it_neither_checks_nor_logs(self, monkeypatch, caplog):
        calls = []
        monkeypatch.setattr(mcp_start_reason, "_CACHE_CAP", 1)
        monkeypatch.setattr(mcp_start_reason, "start_failure", lambda e, h: calls.append(h))
        explain = StartReasons({})
        with caplog.at_level(logging.WARNING, logger=mcp_start_reason.__name__):
            explain("a", "first")
            assert explain("b", "second") == "second"
        assert calls == ["first"]
        assert len(caplog.records) == 1

    def test_a_host_event_is_named_and_crews_own_drop_is_not(self, home):
        report = McpSessionReport()
        report.begin_session([])
        batch = [{"id": "uno", "mcpServers": {"tiny": _launcher_entry("tiny-mcp-62458-missing")}}]
        record_sent_entries(report, batch, "uno", [])
        report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, "tiny", CLOSED)
        assert report.payload()["failures"]["tiny"] == NOT_ON_PATH.row.format(
            command="tiny-mcp-62458-missing"
        )
        report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, "tiny", CLOSED, from_host=False)
        assert report.payload()["failures"]["tiny"] == CLOSED

    def test_a_report_without_entries_is_unchanged(self):
        report = McpSessionReport()
        report.begin_session([])
        report.record_frame(_status("tiny", CLOSED), owned=True)
        payload = report.payload()
        assert payload["failures"] == {"tiny": CLOSED}
        assert "failure_details" not in payload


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
        StartFailure(CLOSED_EARLY, "my-server"),
    ):
        assert f"'{failure.row}'" in text, failure.row
