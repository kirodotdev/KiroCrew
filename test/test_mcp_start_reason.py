"""A failed MCP start names its reason: the panel row says it, and the log, notices and
the row's "Ask the agent" prompt carry the technical step.

The engine reports a server that Crew's launcher could not start as ``MCP error
-32000: Connection closed``. :mod:`kiro_crew.acp.mcp_start_reason` asks the launcher's
own lookup again, on the snapshot of that launch and the engine's search path.
"""

from __future__ import annotations

import asyncio
import logging
import os
import stat
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from kas_agents_helpers import _spec

from kiro_crew.acp import kas_env_launch, mcp_start_reason
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.mcp_start_reason import (
    CANNOT_RUN,
    CLOSED_EARLY,
    NO_SUCH_FILE,
    NOT_ON_PATH,
    StartFailure,
    StartReasons,
    launcher_entry,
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
SECRET = "s3cret-start-reason-value"
SESSION = "dashboard_chat-start-reason-1"
MISSING = "tiny-mcp-start-reason-missing"
ALL_CASES = (NOT_ON_PATH, NO_SUCH_FILE, CANNOT_RUN, CLOSED_EARLY)
BUTTON = "Select Ask the agent"


@pytest.fixture
def home(tmp_path, monkeypatch):
    data_home = tmp_path / "crew-home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    return data_home


@pytest.fixture
def empty(tmp_path):
    """The engine's search path in these tests: one folder that holds nothing."""
    folder = tmp_path / "empty"
    folder.mkdir()
    return {"PATH": str(folder)}


@pytest.fixture
def bin_dir(tmp_path):
    """A folder holding one runnable server, ``tiny-mcp``, on no default PATH."""
    folder = tmp_path / "mcp-servers"
    folder.mkdir()
    server = folder / ("tiny-mcp.cmd" if os.name == "nt" else "tiny-mcp")
    server.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\nexit 0\n")
    server.chmod(server.stat().st_mode | stat.S_IXUSR)
    return folder


def _entry(command: str, home: Path, path: str = "", *, aged: bool = True) -> dict:
    """The entry the KAS projection sends for one agent-file server whose env stayed local.

    *aged*: the launch was written after every file the test made, as a real launch
    is written long after the folders on its PATH."""
    env = {"TOKEN": SECRET, **({"PATH": path} if path else {})}
    spec = _spec(mcpServers={"tiny": {"command": command, "args": ["--flag", SECRET], "env": env}})
    entry = to_client_custom_agent("uno", spec, "p", session_key=SESSION)["mcpServers"]["tiny"]
    assert "kiro_crew.kas_env_shim" in entry["args"], "the case needs the launcher path"
    if aged:
        later = time.time() + 30
        for snapshot in (home / "kas-mcp-launch").iterdir():
            os.utime(snapshot, (later, later))
    return entry


def _cause(entry: dict, child_env) -> StartFailure | None:
    return start_failure(launcher_entry(entry), child_env)


def _not_executable(tmp_path: Path) -> str:
    plain = tmp_path / "tiny-mcp"
    plain.write_text("#!/bin/sh\n")
    plain.chmod(0o600)
    return str(plain)


class TestCause:
    def test_a_bare_command_not_on_the_path(self, home, empty):
        assert _cause(_entry(MISSING, home), empty) == StartFailure(NOT_ON_PATH, MISSING)

    def test_a_command_the_lookup_finds_stopped_before_it_answered(self, home, empty, bin_dir):
        # Also a command the gateway sees and the sandbox hides: the lookup finds it.
        entry = _entry("tiny-mcp", home, path=str(bin_dir))
        assert _cause(entry, empty) == StartFailure(CLOSED_EARLY, "tiny-mcp")

    def test_the_snapshot_path_wins_over_the_engines(self, home, bin_dir, tmp_path):
        nothing = tmp_path / "nothing"
        nothing.mkdir()
        entry = _entry("tiny-mcp", home, path=str(nothing))
        assert _cause(entry, {"PATH": str(bin_dir)}) == StartFailure(NOT_ON_PATH, "tiny-mcp")

    def test_a_folder_that_changed_after_the_launch_names_no_cause(self, home, empty):
        # The search folder is newer than the launch: what the launcher saw is unknown.
        entry = _entry(MISSING, home, aged=False)
        assert _cause(entry, empty) == StartFailure(CLOSED_EARLY, MISSING)

    def test_a_file_that_changed_after_the_launch_names_no_cause(self, home, empty, tmp_path):
        missing = tmp_path / "gone" / "tiny-mcp"
        missing.parent.mkdir()
        entry = _entry(str(missing), home, aged=False)
        assert _cause(entry, empty) == StartFailure(CLOSED_EARLY, str(missing))

    def test_an_absolute_command_that_does_not_exist(self, home, empty, tmp_path):
        missing = str(tmp_path / "gone" / "tiny-mcp")
        assert _cause(_entry(missing, home), empty) == StartFailure(NO_SUCH_FILE, missing)

    @pytest.mark.skipif(os.name == "nt", reason="the execute bit is POSIX")
    def test_an_absolute_command_that_cannot_run(self, home, empty, tmp_path):
        plain = _not_executable(tmp_path)
        assert _cause(_entry(plain, home), empty) == StartFailure(CANNOT_RUN, plain)

    def test_a_relative_path_folder_names_no_cause(self, home, empty):
        # The launcher reads it from the engine's folder, which the gateway cannot see.
        env = {"PATH": os.pathsep.join([empty["PATH"], "node_modules/.bin"])}
        assert _cause(_entry(MISSING, home), env) == StartFailure(CLOSED_EARLY, MISSING)

    @pytest.mark.skipif(os.name == "nt", reason="the execute bit is POSIX")
    def test_a_bare_command_there_but_not_runnable_names_no_cause(self, home, empty):
        Path(empty["PATH"], MISSING).write_text("#!/bin/sh\n")  # no execute bit
        assert _cause(_entry(MISSING, home), empty) == StartFailure(CLOSED_EARLY, MISSING)

    @pytest.mark.skipif(os.name == "nt", reason="the execute bit is POSIX")
    def test_a_file_with_an_execute_bit_is_never_cannot_run(self, home, empty, tmp_path):
        # Kept from running some other way (a noexec mount, say): chmod +x is no fix.
        plain = _not_executable(tmp_path)
        os.chmod(plain, 0o610)  # an execute bit, but not this user's: the lookup skips it
        assert _cause(_entry(plain, home), empty) == StartFailure(CLOSED_EARLY, plain)

    @pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX folder modes")
    def test_a_folder_it_cannot_read_is_not_a_missing_file(self, home, empty, tmp_path):
        locked = tmp_path / "locked"
        locked.mkdir()
        command = str(locked / "tiny-mcp")
        Path(command).write_text("#!/bin/sh\n")
        entry = _entry(command, home)
        locked.chmod(0o600)
        try:
            assert _cause(entry, empty) == StartFailure(CLOSED_EARLY, command)
        finally:
            locked.chmod(0o700)

    def test_a_tree_made_after_the_launch_names_no_cause(self, home, empty, tmp_path):
        missing = tmp_path / "proj" / ".venv" / "bin" / "tiny-mcp"
        entry = _entry(str(missing), home)
        (tmp_path / "proj").mkdir()  # the nearest folder that is there changed later
        later = time.time() + 60
        os.utime(tmp_path / "proj", (later, later))
        assert _cause(entry, empty) == StartFailure(CLOSED_EARLY, str(missing))

    def test_a_launch_file_that_is_gone_names_no_cause(self, home, empty):
        entry = _entry(MISSING, home)
        for snapshot in (home / "kas-mcp-launch").iterdir():
            snapshot.unlink()
        assert _cause(entry, empty) == StartFailure(CLOSED_EARLY, "")

    def test_no_engine_path_names_no_cause(self, home):
        assert _cause(_entry(MISSING, home), None) == StartFailure(CLOSED_EARLY, "")

    def test_a_connection_bridge_keeps_the_host_error(self, home, empty):
        # A bridge's snapshot sits in the bridge leaf, which launched_from does not read.
        entry = _entry(MISSING, home)
        bridges = home / BRIDGE_LEAF
        bridges.mkdir(mode=0o700, exist_ok=True)
        for snapshot in (home / "kas-mcp-launch").iterdir():
            snapshot.rename(bridges / snapshot.name)
        assert _cause(entry, empty) is None

    def test_a_launch_crew_never_wrote_keeps_the_host_error(self, home):
        # A refused write (or a full bridge table) carries the "unwritten" version.
        entry = _entry(MISSING, home)
        args = entry["args"]
        args[args.index("--version") + 1] = kas_env_launch.UNWRITTEN_VERSION
        assert launcher_entry(entry) is None

    @pytest.mark.skipif(os.name == "nt", reason="the execute bit is POSIX")
    def test_an_absolute_folder_names_no_cause(self, home, empty, tmp_path):
        folder = tmp_path / "a-folder"
        folder.mkdir()
        entry = _entry(str(folder), home)
        assert _cause(entry, empty) == StartFailure(CLOSED_EARLY, str(folder))

    def test_a_command_written_with_spaces_names_no_cause(self, home, empty):
        entry = _entry(f"{MISSING} --token {SECRET}", home)
        assert _cause(entry, empty) == StartFailure(CLOSED_EARLY, "")

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
    def test_a_broken_symlink_does_not_exist(self, home, empty, tmp_path):
        link = tmp_path / "tiny-mcp"
        link.symlink_to(tmp_path / "gone")
        entry = _entry(str(link), home)
        assert _cause(entry, empty) == StartFailure(NO_SUCH_FILE, str(link))

    def test_entries_that_never_went_through_the_launcher_keep_the_host_error(self, bin_dir):
        assert launcher_entry(None) is None
        assert launcher_entry({"url": "https://example.invalid/mcp"}) is None
        assert launcher_entry({"command": "tiny-mcp", "args": [], "env": {}}) is None

    def test_a_kept_entry_holds_no_env_value_or_server_argument(self, home):
        entry = _entry(MISSING, home)
        entry["env"]["TOKEN"] = SECRET  # an entry whose env did not stay local
        kept = launcher_entry(entry)
        assert kept is not None and SECRET not in str(kept) and "TOKEN" not in str(kept)
        assert set(kept["env"]) == {"KIROCREW_HOME"}


class TestCopy:
    def test_the_row_texts_are_the_ruled_ones(self):
        rows = [case.row.format(command="my-server") for case in ALL_CASES]
        assert rows == [
            "Kiro Crew could not find the command my-server. Select Ask the agent to locate it.",
            "the file my-server does not exist. Select Ask the agent to correct the path.",
            "the file my-server is not allowed to run. Select Ask the agent to fix it.",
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


def _shaped(reasons: StartReasons, failures: dict) -> dict:
    out = {"failures": dict(failures)}
    reasons.shape(out)
    return out


def _failed_once(entry: dict, child_env, host_error: str = CLOSED) -> McpSessionReport:
    """A report whose server ``tiny`` (sent as *entry*) failed once, its lookup settled."""
    report = McpSessionReport()
    report.begin_session([])
    report.start_failure_reason = StartReasons(report, {"tiny": entry}, child_env)

    async def run() -> None:
        report.record_frame(_status("tiny", host_error), owned=True)
        await _settled(report)

    asyncio.run(run())
    return report


class TestPrompt:
    """The row's "Ask the agent" prompt can do the step: case, command and hint, nothing else."""

    def _named(self, entry: dict, child_env, host_error: str = CLOSED) -> tuple[str, str, str]:
        report = _failed_once(entry, child_env, host_error)
        hint = report._failures["tiny"]
        out = _shaped(report.start_failure_reason, {"tiny": hint})
        return hint, out["failures"]["tiny"], out.get("failure_details", {}).get("tiny", "")

    def _check(self, detail: str, case_id: str, command: str, *steps: str) -> None:
        assert f"Case: {case_id}." in detail
        assert f"Command as written: {command}." in detail
        for step in steps:
            assert step in detail, step
        assert SECRET not in detail and "--flag" not in detail and "TOKEN" not in detail
        assert BUTTON not in detail

    def test_not_on_path(self, home, empty):
        hint, row, detail = self._named(_entry(MISSING, home), empty)
        assert (hint, row) == (
            StartFailure(NOT_ON_PATH, MISSING).hint,
            StartFailure(NOT_ON_PATH, MISSING).row,
        )
        self._check(detail, "command-not-on-path", MISSING, "mcp.extra_path_dirs", "config.json")

    def test_missing_file(self, home, empty, tmp_path):
        missing = str(tmp_path / "gone" / "tiny-mcp")
        _, row, detail = self._named(_entry(missing, home), empty)
        assert row == NO_SUCH_FILE.row.format(command=missing)
        self._check(detail, "file-missing", missing, "Correct the command path in the agent file")

    @pytest.mark.skipif(os.name == "nt", reason="the execute bit is POSIX")
    def test_not_executable(self, home, empty, tmp_path):
        plain = _not_executable(tmp_path)
        _, row, detail = self._named(_entry(plain, home), empty)
        assert row == CANNOT_RUN.row.format(command=plain)
        self._check(detail, "file-not-executable", plain, "executable bit", "chmod +x")

    def test_stopped_early(self, home, empty, bin_dir):
        _, row, detail = self._named(_entry("tiny-mcp", home, path=str(bin_dir)), empty)
        assert row == CLOSED_EARLY.row
        self._check(detail, "stopped-before-answer", "tiny-mcp", "with its arguments")

    def test_the_host_text_gets_no_row_or_detail(self, home, empty, bin_dir):
        timeout = "MCP error -32001: Request timed out"
        entry = _entry("tiny-mcp", home, path=str(bin_dir))
        assert self._named(entry, empty, timeout) == (timeout, timeout, "")

    def test_a_reason_the_host_replaced_loses_its_row_and_detail(self, home, empty):
        report = _failed_once(_entry(MISSING, home), empty)
        assert report.payload()["failures"]["tiny"] == NOT_ON_PATH.row.format(command=MISSING)
        assert _shaped(report.start_failure_reason, {"tiny": "a later host error"}) == {
            "failures": {"tiny": "a later host error"}
        }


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


def _logged(caplog) -> list[str]:
    """This module's own log lines: the capture also holds what other loggers propagate."""
    return [r.getMessage() for r in caplog.records if r.name == mcp_start_reason.__name__]


def _report(home: Path, command: str, child_env) -> McpSessionReport:
    report = McpSessionReport()
    report.begin_session([])
    batch = [{"id": "uno", "mcpServers": {"tiny": _entry(command, home)}}]
    record_sent_entries(report, batch, "uno", [], SimpleNamespace(_child_search_env=child_env))
    return report


async def _settled(report: McpSessionReport) -> None:
    tasks = list(report.start_failure_reason._tasks)
    if tasks:
        await asyncio.gather(*tasks)


class TestReport:
    def test_the_host_text_shows_at_once_then_the_named_cause(self, home, empty, caplog):
        failure = StartFailure(NOT_ON_PATH, MISSING)

        async def run() -> tuple[dict, dict, str]:
            report = _report(home, MISSING, empty)
            assert report.record_frame(_status("tiny", CLOSED), owned=True)
            first = report.payload()
            await _settled(report)
            return first, report.payload(), report.problem_summary()

        with caplog.at_level(logging.WARNING, logger=mcp_start_reason.__name__):
            first, after, summary = asyncio.run(run())
        assert first["failures"] == {"tiny": CLOSED} and "failure_details" not in first
        assert after["failures"] == {"tiny": failure.row}
        assert after["failure_details"]["tiny"].endswith(f"What to do: {failure.hint}")
        # Everything but the panel gets the hint, never the row's button text.
        assert failure.hint in summary and BUTTON not in summary
        assert _logged(caplog) == [
            f"MCP server 'tiny' failed to start in this session: {failure.hint}"
        ]
        assert SECRET not in " ".join(_logged(caplog)) + str(after) + summary

    def test_an_answer_for_a_failure_that_moved_on_is_dropped(self, home, empty):
        async def run() -> dict:
            report = _report(home, MISSING, empty)
            report.record_frame(_status("tiny", CLOSED), owned=True)
            report.record_frame(_status("tiny", "a later host error"), owned=True)
            await _settled(report)
            return report.payload()

        assert asyncio.run(run())["failures"] == {"tiny": "a later host error"}

    def test_a_retry_is_looked_up_again(self, home, empty, monkeypatch):
        answers = iter([StartFailure(NOT_ON_PATH, MISSING), StartFailure(CLOSED_EARLY, MISSING)])
        monkeypatch.setattr(mcp_start_reason, "start_failure", lambda e, env: next(answers))

        async def run() -> list[str]:
            report = _report(home, MISSING, empty)
            seen = []
            for _ in range(2):
                report.record_frame(_status("tiny", CLOSED), owned=True)
                await _settled(report)
                seen.append(report.payload()["failures"]["tiny"])
            return seen

        assert asyncio.run(run()) == [NOT_ON_PATH.row.format(command=MISSING), CLOSED_EARLY.row]

    def test_a_slow_lookup_names_no_cause(self, home, empty, monkeypatch):
        gate = threading.Event()
        # The lookup waits on the gate, so a limit of 0 has always run out first.
        monkeypatch.setattr(mcp_start_reason, "_LOOKUP_SECS", 0)
        monkeypatch.setattr(mcp_start_reason, "start_failure", lambda e, env: gate.wait())

        async def run() -> str:
            report = _report(home, MISSING, empty)
            report.record_frame(_status("tiny", CLOSED), owned=True)
            await _settled(report)
            return report.payload()["failures"]["tiny"]

        try:
            assert asyncio.run(run()) == CLOSED_EARLY.row
        finally:
            gate.set()

    def test_stuck_lookups_hold_at_most_the_thread_bound(self, home, empty, monkeypatch):
        gate = threading.Event()
        monkeypatch.setattr(mcp_start_reason, "_THREADS", threading.BoundedSemaphore(1))
        monkeypatch.setattr(mcp_start_reason, "_LOOKUP_SECS", 0)
        monkeypatch.setattr(mcp_start_reason, "start_failure", lambda e, env: gate.wait())

        async def run() -> tuple[str, int]:
            report = _report(home, MISSING, empty)
            report.record_frame(_status("tiny", CLOSED), owned=True)
            await _settled(report)  # one thread stays stuck on the gate
            stuck = sum(t.name == "mcp-start-reason" for t in threading.enumerate())
            report.record_frame(_status("tiny", f"again: {CLOSED}"), owned=True)
            await _settled(report)  # the retry finds no free slot and starts no thread
            alive = sum(t.name == "mcp-start-reason" for t in threading.enumerate())
            return report.payload()["failures"]["tiny"], alive - stuck

        try:
            assert asyncio.run(run()) == (CLOSED_EARLY.row, 0)
        finally:
            gate.set()

    def test_a_lookup_that_raises_names_no_cause(self, home, empty, monkeypatch):
        def boom(entry, env):
            raise OSError("stat failed")

        monkeypatch.setattr(mcp_start_reason, "start_failure", boom)
        report = _failed_once(_entry(MISSING, home), empty)
        assert report.payload()["failures"]["tiny"] == CLOSED_EARLY.row

    def test_with_no_running_loop_it_looks_nothing_up(self, home, empty, monkeypatch):
        # No loop means no time limit, so nothing runs: the host's text stays.
        monkeypatch.setattr(mcp_start_reason, "start_failure", lambda e, env: 1 / 0)
        reasons = StartReasons(McpSessionReport(), {"tiny": _entry(MISSING, home)}, empty)
        assert reasons("tiny", CLOSED) == CLOSED

    def test_an_answer_for_an_earlier_attempt_is_dropped(self, home, empty):
        async def run() -> dict:
            report = _report(home, MISSING, empty)
            old = report.start_failure_reason
            report.record_frame(_status("tiny", CLOSED), owned=True)
            report.begin_session([])  # a new attempt (a load that fell back, an agent switch)
            assert report.start_failure_reason is None
            report.start_failure_reason = old  # even one that kept the same object
            report.record_frame(_status("tiny", CLOSED), owned=True)
            await asyncio.gather(*old._tasks)
            return report.payload()

        # The first lookup is still pending, so the second failure starts none.
        assert asyncio.run(run())["failures"]["tiny"] == CLOSED

    def test_past_the_cap_it_looks_nothing_up(self, home, empty, monkeypatch):
        calls = []
        monkeypatch.setattr(mcp_start_reason, "_CACHE_CAP", 1)
        monkeypatch.setattr(mcp_start_reason, "start_failure", lambda e, env: calls.append(e))
        reasons = StartReasons(McpSessionReport(), {"tiny": _entry(MISSING, home)}, empty)

        async def run() -> str:
            reasons("tiny", CLOSED)
            return reasons("tiny", f"again: {CLOSED}")

        assert asyncio.run(run()) == f"again: {CLOSED}"
        assert len(calls) <= 1

    def test_a_server_it_has_no_entry_for_keeps_the_host_text(self, home, empty):
        report = _report(home, MISSING, empty)
        report.record_frame(_status("other", f"other: {CLOSED}"), owned=True)
        payload = report.payload()
        assert payload["failures"]["other"] == f"other: {CLOSED}"
        assert "failure_details" not in payload

    def test_a_host_event_is_named_and_crews_own_drop_is_not(self, home, empty):
        async def run() -> tuple[str, str]:
            report = _report(home, MISSING, empty)
            report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, "tiny", CLOSED)
            await _settled(report)
            named = report.payload()["failures"]["tiny"]
            report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, "tiny", CLOSED, from_host=False)
            await _settled(report)
            return named, report.payload()["failures"]["tiny"]

        assert asyncio.run(run()) == (NOT_ON_PATH.row.format(command=MISSING), CLOSED)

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
        StartFailure(CLOSED_EARLY, "my-server"),
    ):
        assert f"'{failure.row}'" in text, failure.row
