"""Interactive-command detection at the tool layer (RFC §14.6 / SPEC-ADDENDUM §6).

Pre-dispatch: ``classify_interactive_command`` is a TABLE over known
programs — pagers, editors, REPLs reading stdin, package-manager confirmations,
credential prompts — producing a risk class and a non-interactive HINT; it never
rewrites the command. Post-stall: STUCK_INPUT (Linux) or a ``platform_limited``
no-progress verdict on a prompt-shaped command is classified ``waiting_input``
and yielded as a typed status BEFORE any action, so a scheduler can release the
slot. Never auto-answers; never marks a side-effecting command ``safe_retry``.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import platform_compat
from kiro_crew.acp import session_handle_dispatch
from kiro_crew.acp.liveness import (
    EVIDENCE_PLATFORM_LIMITED,
    INTERACTIVE_CONFIRM,
    INTERACTIVE_EDITOR,
    INTERACTIVE_NARROWING_RISKS,
    INTERACTIVE_NONE,
    INTERACTIVE_PAGER,
    INTERACTIVE_PROMPT,
    INTERACTIVE_REPL,
    NOT_INTERACTIVE,
    VERDICT_STUCK_INPUT,
    VERDICT_UNKNOWN,
    VERDICT_WORKING,
    ToolCallState,
    classify_interactive_command,
    non_interactive_hint,
)
from kiro_crew.acp.session_handle import (
    INTERACTIVE_POLICY_WAIT,
    AcpSessionHandle,
    WatchdogSettings,
)
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_STRUCTURED_STATUS,
    METHOD_SESSION_UPDATE,
    STATUS_ORIGIN_LIVENESS_ORACLE,
    STOP_REASON_TOOL_STALL,
    WAIT_REASON_INPUT,
    JsonRpcMessage,
)
from kiro_crew.testing.clock import ManualClock

# ── The classifier table ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "command, risk, program",
    [
        ("less README.md", INTERACTIVE_PAGER, "less"),
        ("man tar", INTERACTIVE_PAGER, "man"),
        ("git log --oneline", INTERACTIVE_PAGER, "git log"),
        ("git diff HEAD~1", INTERACTIVE_PAGER, "git diff"),
        ("git stash list", INTERACTIVE_PAGER, "git stash"),
        ("vim notes.md", INTERACTIVE_EDITOR, "vim"),
        ("nano /etc/hosts", INTERACTIVE_EDITOR, "nano"),
        ("git commit", INTERACTIVE_EDITOR, "git commit"),
        ("git rebase -i HEAD~3", INTERACTIVE_EDITOR, "git rebase -i"),
        ("git add -p", INTERACTIVE_PROMPT, "git add -p"),
        ("python", INTERACTIVE_REPL, "python"),
        ("node", INTERACTIVE_REPL, "node"),
        ("psql", INTERACTIVE_REPL, "psql"),
        ("cat", INTERACTIVE_REPL, "cat"),
        ("python3 -u", INTERACTIVE_REPL, "python3"),
        # Only a single ``|`` feeds a segment's stdin; these still read the tool's.
        ("python3 | tee out.txt", INTERACTIVE_REPL, "python3"),
        ("make || cat", INTERACTIVE_REPL, "cat"),
        ("make && python3", INTERACTIVE_REPL, "python3"),
        ("make; node", INTERACTIVE_REPL, "node"),
        ("echo hi | cat\ncat", INTERACTIVE_REPL, "cat"),
        # A pipe does not answer a prompt or a confirmation read from the terminal.
        ("echo hi | ssh host", INTERACTIVE_PROMPT, "ssh"),
        ("make | apt-get install jq", INTERACTIVE_CONFIRM, "apt-get"),
        # A database client's positional word and option values name the
        # database or connection, not something to run.
        ("psql mydb", INTERACTIVE_REPL, "psql"),
        ('psql "$DATABASE_URL"', INTERACTIVE_REPL, "psql"),
        ("psql -h localhost -U postgres mydb", INTERACTIVE_REPL, "psql"),
        ("psql -h localhost -p 5432 -U postgres -d mydb", INTERACTIVE_REPL, "psql"),
        ("mysql mydb", INTERACTIVE_REPL, "mysql"),
        ("mysql -u root -h 127.0.0.1 mydb", INTERACTIVE_REPL, "mysql"),
        ("sqlite3 app.db", INTERACTIVE_REPL, "sqlite3"),
        ("sqlite3 -header app.db", INTERACTIVE_REPL, "sqlite3"),
        ("sqlite3 -separator , app.db", INTERACTIVE_REPL, "sqlite3"),
        ("sqlite3 -init init.sql app.db", INTERACTIVE_REPL, "sqlite3"),
        ("sqlite3 -mmap 8192 app.db", INTERACTIVE_REPL, "sqlite3"),
        ("sqlite3 -escape off app.db", INTERACTIVE_REPL, "sqlite3"),
        # A value glued to its option (``-Ualice``) is not a bundle of flags.
        ("psql -hlocalhost -Ualice mydb", INTERACTIVE_REPL, "psql"),
        ("mysql -uroot -pSecret mydb", INTERACTIVE_REPL, "mysql"),
        ("mysql -udeveloper mydb", INTERACTIVE_REPL, "mysql"),
        ("apt-get install jq", INTERACTIVE_CONFIRM, "apt-get"),
        ("dnf install jq", INTERACTIVE_CONFIRM, "dnf"),
        ("pacman -S vim", INTERACTIVE_CONFIRM, "pacman"),
        ("pip uninstall requests", INTERACTIVE_CONFIRM, "pip"),
        ("npm init", INTERACTIVE_CONFIRM, "npm"),
        ("sudo apt-get install -y jq", INTERACTIVE_PROMPT, "sudo"),
        ("ssh build-host uptime", INTERACTIVE_PROMPT, "ssh"),
        # The proposed BatchMode replacement is not treated as proof of no prompt:
        # a FIDO/sk PIN or an encrypted key's passphrase may still be asked for.
        (
            "ssh -o StrictHostKeyChecking=yes -o NumberOfPasswordPrompts=0 "
            "-o PasswordAuthentication=no -o KbdInteractiveAuthentication=no build-host uptime",
            INTERACTIVE_PROMPT,
            "ssh",
        ),
        ("scp file host:/tmp/", INTERACTIVE_PROMPT, "scp"),
        ("gpg --decrypt secret.gpg", INTERACTIVE_PROMPT, "gpg"),
        ("docker login registry", INTERACTIVE_PROMPT, "docker"),
        ("gh auth login", INTERACTIVE_PROMPT, "gh"),
        ("aws configure", INTERACTIVE_PROMPT, "aws"),
    ],
)
def test_known_interactive_shapes(command, risk, program):
    found = classify_interactive_command(command)
    assert found.risk == risk
    assert found.program == program
    assert found.hint, "every positive match carries a non-interactive hint"
    assert found.reason


@pytest.mark.parametrize(
    "command",
    [
        "git -P log --oneline",
        "git --no-pager diff",
        "git log | head -20",
        "git log > log.txt",
        "less README.md | grep foo",
        "git commit -m 'msg'",
        "git commit --no-edit",
        "git rebase main",
        "git add .",
        "git stash",
        "python -c 'print(1)'",
        "python script.py",
        "python -m pytest -q",
        "node app.js",
        "psql -c 'select 1'",
        "psql < schema.sql",
        "psql -h localhost -U postgres mydb -c 'select 1'",
        "psql --command='select 1' mydb",
        "psql -f schema.sql mydb",
        "psql --file=schema.sql mydb",
        "psql mydb < schema.sql",
        "cat schema.sql | psql mydb",
        "psql -tAc 'select 1' mydb",
        "psql -l",
        "psql --version",
        "psql -?",
        "mysql -Bse 'select 1' mydb",
        "mysql -?",
        "mysql -u root mydb -e 'select 1'",
        "mysql --execute='select 1' mydb",
        "mysql mydb < dump.sql",
        "mysql --version",
        "sqlite3 app.db 'select 1'",
        "sqlite3 app.db .tables",
        "sqlite3 app.db < schema.sql",
        "sqlite3 -version",
        "mysql -I",
        "psql -h db -U app mydb \\\n  -c 'select pg_sleep(900)'",
        "mysql -h db -u app mydb \\\n  -e 'select sleep(900)'",
        "psql \\\n  -h db -U app -d mydb \\\n  -f migrate.sql",
        "docker build -t app . 2>&1 | \\\n  cat",
        "redis-cli ping",
        "redis-cli -h cache get key",
        "node -p '1+1'",
        "cat file.txt",
        "cat < file.txt",
        "apt-get install -y jq",
        "apt-get -qy install jq",
        "dnf --assumeyes install jq",
        "pacman -S --noconfirm vim",
        "pip uninstall -y requests",
        "pip install requests",
        "npm init -y",
        "npm install",
        "sudo -n ls /root",
        "sudo -S ls /root",
        "ssh -o BatchMode=yes host uptime",
        "scp -B file host:/tmp/",
        "gpg --batch --decrypt secret.gpg",
        "docker ps",
        "docker login --password-stdin registry",
        "gh pr list",
        "aws s3 ls",
        "emacs --batch -l build.el",
        "long-build release > build.log 2>&1",
        "ls -la",
        "",
    ],
)
def test_non_interactive_shapes(command):
    assert classify_interactive_command(command) == NOT_INTERACTIVE
    assert non_interactive_hint(command) == ""


@pytest.mark.parametrize(
    "command",
    [
        "echo hi | cat",
        "git log --oneline | cat",
        "man ls | cat",
        "ls | less | cat",
        "docker build -t app . 2>&1 | cat",
        "docker build -t app . 2>&1 |\n  cat",
        "./deploy.sh | cat",
        "echo 'print(1)' | python3",
        "curl -sSL https://install.example.com/get.py | python3 -",
        "cat package.json | node",
        "cat <<EOF\nhi\nEOF",
        "python3 - <<'EOF'\nprint(1)\nEOF",
    ],
)
def test_a_program_fed_by_a_pipe_does_not_read_the_tool_stdin(command):
    """After a ``|`` a REPL-shaped reader reads the previous segment's output
    and ends with it, so it is not waiting on the tool's open stdin."""
    assert classify_interactive_command(command) == NOT_INTERACTIVE


def test_json_wrapped_tool_input_is_unwrapped():
    found = classify_interactive_command('{"command": "git log --graph", "cwd": "/x"}')
    assert found.risk == INTERACTIVE_PAGER
    assert found.program == "git log"


@pytest.mark.parametrize(
    "cmd, program",
    [
        ("git rebase --continue", "git rebase --continue"),
        ("git cherry-pick --continue", "git cherry-pick --continue"),
        ("git merge --continue", "git merge --continue"),
        ("git revert --continue", "git revert --continue"),
        ("git revert HEAD", "git revert"),
        ("git revert abc1234", "git revert"),
    ],
)
def test_sequencer_steps_that_write_a_commit_message_are_editor_commands(cmd, program):
    found = classify_interactive_command(cmd)
    assert found.risk == INTERACTIVE_EDITOR, cmd
    assert found.program == program
    assert found.side_effecting
    # The hint it offers must not itself be flagged, or the agent loops on it.
    assert classify_interactive_command(found.hint) == NOT_INTERACTIVE, found.hint


@pytest.mark.parametrize(
    "cmd",
    [
        "git rebase origin/main",
        "git revert --no-edit HEAD",
        "git revert -n HEAD",
        "git revert --no-commit HEAD",
        "git revert --abort",
        "git cherry-pick --abort",
        "git cherry-pick abc1234",
        "git merge --abort",
        # ``git am --continue`` commits with the patch's own message and
        # never starts the editor, with or without a terminal.
        "git am --continue",
    ],
)
def test_sequencer_steps_that_keep_the_message_are_not_editor_commands(cmd):
    assert classify_interactive_command(cmd) == NOT_INTERACTIVE, cmd


def test_global_options_with_a_value_do_not_hide_the_subcommand():
    for cmd in (
        "git -C /x rebase --continue",
        "git --git-dir /x/.git --work-tree /x merge --continue",
        "git -c color.ui=never cherry-pick --continue",
        "git -C /x -c user.name=a commit",
    ):
        assert classify_interactive_command(cmd).risk == INTERACTIVE_EDITOR, cmd
    assert classify_interactive_command("git -C /x log").program == "git log"


def test_a_non_interactive_editor_override_clears_the_editor_rows():
    for cmd in (
        "git -c core.editor=true rebase --continue",
        "git -c core.editor=: merge --continue",
        "GIT_EDITOR=true git cherry-pick --continue",
        "GIT_EDITOR=true git revert HEAD",
        "env GIT_EDITOR=true git -C /x commit",
        "GIT_SEQUENCE_EDITOR=true git rebase -i HEAD~3",
        "git -c sequence.editor=true rebase -i HEAD~3",
    ):
        assert classify_interactive_command(cmd) == NOT_INTERACTIVE, cmd


def test_an_override_naming_a_real_editor_does_not_clear_the_row():
    for cmd in (
        "git -c core.editor=vim rebase --continue",
        "GIT_EDITOR=vim git merge --continue",
        # The environment variable wins over ``-c core.editor``.
        "GIT_EDITOR=vim git -c core.editor=true rebase --continue",
        # The sequence editor covers only the todo list, not commit messages.
        "GIT_SEQUENCE_EDITOR=true git rebase --continue",
    ):
        assert classify_interactive_command(cmd).risk == INTERACTIVE_EDITOR, cmd


def test_env_assignments_and_wrappers_are_skipped():
    assert classify_interactive_command("FOO=1 env BAR=2 nohup python").risk == INTERACTIVE_REPL
    assert classify_interactive_command("timeout 30 python").risk == INTERACTIVE_REPL
    assert classify_interactive_command("nice -n 10 vim x").risk == INTERACTIVE_EDITOR
    assert classify_interactive_command("exec less x").risk == INTERACTIVE_PAGER


@pytest.mark.parametrize(
    "spelling, bare",
    [
        ("git.exe rebase -i HEAD~3", "git rebase -i HEAD~3"),
        ("GIT.EXE rebase -i HEAD~3", "git rebase -i HEAD~3"),
        ("Git rebase -i HEAD~3", "git rebase -i HEAD~3"),
        ("vim.exe notes.txt", "vim notes.txt"),
        ("C:\\tools\\vim.exe notes.txt", "vim notes.txt"),
        ("python.exe", "python"),
        ("ssh.exe host", "ssh host"),
        ("git.exe log", "git log"),
        ("FOO=C:\\tmp\\x vim.exe notes.txt", "FOO=1 vim notes.txt"),
    ],
)
def test_windows_reads_the_program_word_the_way_windows_runs_it(monkeypatch, spelling, bare):
    """On Windows ``git.exe``, ``Git`` and ``C:\\tools\\vim.exe`` are ``git`` and ``vim``;
    POSIX keeps its exact, case-sensitive basename, so there they match nothing."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    found, expected = classify_interactive_command(spelling), classify_interactive_command(bare)
    assert expected.risk != INTERACTIVE_NONE
    assert (found.risk, found.narrowing_eligible) == (expected.risk, expected.narrowing_eligible)

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert classify_interactive_command(spelling).risk == INTERACTIVE_NONE


def test_windows_never_reads_a_path_valued_assignment_as_the_program(monkeypatch):
    """``X=C:/tools/vim.exe`` is an assignment, not the program ``vim``."""
    command = "env.exe X=C:/tools/vim.exe sleep.exe 900"
    for is_windows in (True, False):
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", is_windows)
        assert classify_interactive_command(command).risk == INTERACTIVE_NONE, is_windows


def test_non_interactive_sudo_classifies_what_it_wraps():
    found = classify_interactive_command("sudo -n apt-get install jq")
    assert found.risk == INTERACTIVE_CONFIRM
    assert found.program == "apt-get"


def test_a_prompt_outranks_an_earlier_pager_in_a_pipeline():
    """The pager is advisory (stdout is a pipe under the tool); the prompt is
    what would actually hang."""
    found = classify_interactive_command("git log | ssh host 'cat > log'")
    assert found.risk == INTERACTIVE_PROMPT
    assert found.program == "ssh"


def test_first_positive_segment_wins_among_equals():
    found = classify_interactive_command("ls; python; node")
    assert found.program == "python"


def test_narrowing_eligibility_excludes_the_pager():
    assert INTERACTIVE_PAGER not in INTERACTIVE_NARROWING_RISKS
    assert not classify_interactive_command("git log").narrowing_eligible
    for cmd in ("vim x", "python", "apt-get install jq", "ssh host"):
        assert classify_interactive_command(cmd).narrowing_eligible, cmd


def test_replay_safety_is_fail_closed():
    """Only a read-only viewer is a safe replay; everything else may have acted."""
    assert classify_interactive_command("git log").replay_safe
    assert classify_interactive_command("less x").replay_safe
    assert classify_interactive_command("cat").replay_safe
    for cmd in (
        "git commit",
        "python",
        "apt-get install jq",
        "ssh host reboot",
        "sudo rm -rf build",
        "npm init",
        "vim x",
    ):
        assert not classify_interactive_command(cmd).replay_safe, cmd
    # An unmatched command is never "safe": the classifier has no verdict on it.
    assert not NOT_INTERACTIVE.replay_safe
    assert not classify_interactive_command("ls").replay_safe


def test_classifier_never_raises_on_garbage():
    for junk in (None, 12, "\x00\x00", "|||", "&& && ;;", '{"command": 5}', "'unterminated"):
        found = classify_interactive_command(junk)  # type: ignore[arg-type]
        assert found.risk in {
            INTERACTIVE_NONE,
            INTERACTIVE_PAGER,
            INTERACTIVE_EDITOR,
            INTERACTIVE_REPL,
            INTERACTIVE_CONFIRM,
            INTERACTIVE_PROMPT,
        }


def test_hints_are_proposals_not_rewrites():
    """The hint names the non-interactive form; the classifier never returns a
    rewritten command, and every hint keeps the original program visible."""
    for cmd, expect in (
        ("git log", "git -P log"),
        ("apt-get install jq", "apt-get -y"),
        ("ssh host", "NumberOfPasswordPrompts=0"),
        ("python", "python -c"),
        ("psql mydb", "psql … < script.sql"),
        ("git commit", "git commit -m"),
    ):
        assert expect in non_interactive_hint(cmd), cmd


# ── Dispatch: classification rides the in-flight tool state ─────────────────


def _handle(watchdog: WatchdogSettings | None = None) -> AcpSessionHandle:
    rt = MagicMock()
    rt._last_activity = time.monotonic()
    rt.pid = None
    rt.acp_backend = "kiro"
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    rt.send_request = AsyncMock(return_value=1)
    return AcpSessionHandle("sA", asyncio.Queue(), rt, watchdog=watchdog)


def _tool_call_msg(command: str, *, kind: str = "execute", tool_call_id: str = "c1"):
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE,
        params={
            "sessionId": "sA",
            "update": {
                "sessionUpdate": "tool_call",
                "toolCallId": tool_call_id,
                "title": "run a command",
                "kind": kind,
                "rawInput": {"command": command},
            },
        },
    )


def test_shell_tool_call_is_classified_at_dispatch():
    handle = _handle()
    handle._handle_update(_tool_call_msg("apt-get install jq"))
    assert handle.inflight_interactive is not None
    assert handle.inflight_interactive.risk == INTERACTIVE_CONFIRM
    assert handle._inflight_tool is not None
    assert handle._inflight_tool.interactive_risk == INTERACTIVE_CONFIRM
    assert handle._inflight_tool_call_id == "c1"


def test_non_shell_tool_call_is_never_interactive_risk():
    handle = _handle()
    handle._handle_update(_tool_call_msg("python", kind="read"))
    assert handle.inflight_interactive is None
    assert handle._inflight_tool is not None
    assert handle._inflight_tool.interactive_risk == INTERACTIVE_NONE


def test_classification_reads_the_trusted_command_not_the_title():
    """The title is LLM-authored prose; the command bytes decide."""
    handle = _handle()
    msg = _tool_call_msg("ls -la")
    msg.params["update"]["title"] = "vim notes.md"
    handle._handle_update(msg)
    assert handle.inflight_interactive == NOT_INTERACTIVE


def test_tool_result_clears_the_classification():
    handle = _handle()
    handle._handle_update(_tool_call_msg("python"))
    assert handle.inflight_interactive is not None
    handle._handle_update(
        JsonRpcMessage(
            method=METHOD_SESSION_UPDATE,
            params={
                "sessionId": "sA",
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "c1",
                    "status": "completed",
                    "rawOutput": {"items": [{"Text": "done"}]},
                },
            },
        )
    )
    assert handle.inflight_interactive is None
    assert handle._inflight_tool_call_id == ""


# ── Dispatch: post-stall classification → waiting_input ─────────────────────


class _SilentQueue:
    """Empty but for the answer to a cancel. With a ``clock`` installed on the
    dispatch module, each poll advances it by ``tick`` instead of sleeping, so
    the turn's ceiling counts polls rather than the runner's wall time."""

    def __init__(self, tick: float = 0.02, clock: ManualClock | None = None) -> None:
        self._tick = tick
        self._clock = clock
        self._items: list[JsonRpcMessage] = []

    async def get(self):
        if self._items:
            return self._items.pop(0)
        if self._clock is None:
            await asyncio.sleep(self._tick)
        else:
            self._clock.advance(self._tick)
            await asyncio.sleep(0)
        raise asyncio.TimeoutError

    def put_nowait(self, item: JsonRpcMessage) -> None:
        self._items.append(item)

    def qsize(self) -> int:
        return len(self._items)


#: The engine's answer to the stalled prompt (request 1) once it took the cancel.
_CANCELLED_ANSWER = JsonRpcMessage(id=1, result={"stopReason": "cancelled"})


def _stalling(
    wd: WatchdogSettings,
    command: str,
    verdict: str,
    evidence: str,
    clock: ManualClock | None = None,
) -> AcpSessionHandle:
    handle = _handle(watchdog=wd)
    handle._turn_done.clear()
    handle._stale_eligible = False
    handle._handle_update(_tool_call_msg(command))  # real dispatch path → classification
    handle._queue = _SilentQueue(clock=clock)  # type: ignore[assignment]
    handle._oracle.check_tool = lambda pid, tool: (verdict, evidence)  # type: ignore[method-assign]

    async def _answer(method: str, *args: object, **kwargs: object) -> None:
        if method == "session/cancel":
            handle._queue.put_nowait(_CANCELLED_ANSWER)

    handle._runtime.send_notification.side_effect = _answer
    return handle


async def _drain(handle: AcpSessionHandle, timeout: float):
    return [ev async for ev in handle._dispatch_events(1, timeout)]


_FAST = dict(check_after_secs=0.01, tool_stall_hard_cap_secs=999.0, model_silent_probe_secs=999.0)
_PLATFORM_FLAT = (
    f"{EVIDENCE_PLATFORM_LIMITED}: shell child 42 alive, subtree flat (cpu +0ns "
    "(darwin cpu-only)); stdin-block evidence unavailable on this platform"
)
_STUCK = "stuck_input: pid 42 blocked reading /dev/tty with flat subtree"


@pytest.mark.asyncio
async def test_stuck_input_yields_waiting_input_status_before_the_stall_terminal():
    wd = WatchdogSettings(tool_stall_suspect_secs=999.0, stale_window_secs=999.0, **_FAST)
    handle = _stalling(wd, "ssh build-host uptime", VERDICT_STUCK_INPUT, _STUCK)

    events = await _drain(handle, timeout=5.0)

    assert [e.kind for e in events] == [EVENT_STRUCTURED_STATUS, EVENT_COMPLETE]
    status_ev, complete = events
    assert status_ev.status is not None
    assert status_ev.status.is_waiting
    assert status_ev.status.wait_reason == WAIT_REASON_INPUT
    assert status_ev.status.origin == STATUS_ORIGIN_LIVENESS_ORACLE
    assert status_ev.status.tool_call_id == "c1"
    assert status_ev.tool_call_id == "c1"
    assert status_ev.status.cancellable and not status_ev.status.resumable
    assert status_ev.status.evidence.startswith("stuck_input: ")
    # The existing non-lethal recovery still runs (policy "cancel") and the
    # terminal carries the SAME typed status.
    assert complete.stop_reason == STOP_REASON_TOOL_STALL
    assert complete.status is status_ev.status
    assert "verdict=stuck_input" in complete.text


@pytest.mark.asyncio
async def test_side_effecting_command_is_never_a_safe_retry():
    """``ssh host reboot`` may have run: the status must not invite a replay."""
    wd = WatchdogSettings(tool_stall_suspect_secs=999.0, stale_window_secs=999.0, **_FAST)
    handle = _stalling(wd, "ssh build-host reboot", VERDICT_STUCK_INPUT, _STUCK)
    events = await _drain(handle, timeout=5.0)
    assert events[0].status is not None
    assert events[0].status.safe_retry is False


@pytest.mark.asyncio
async def test_read_only_pager_without_output_is_a_safe_retry():
    wd = WatchdogSettings(tool_stall_suspect_secs=999.0, stale_window_secs=999.0, **_FAST)
    handle = _stalling(wd, "git log --oneline", VERDICT_STUCK_INPUT, _STUCK)
    events = await _drain(handle, timeout=5.0)
    assert events[0].status is not None
    assert events[0].status.safe_retry is True


@pytest.mark.asyncio
async def test_a_command_that_already_streamed_output_is_not_a_safe_retry():
    """Recorded output means the command acted; a retry is never proposed as safe."""
    wd = WatchdogSettings(tool_stall_suspect_secs=999.0, stale_window_secs=999.0, **_FAST)
    handle = _stalling(wd, "git log --oneline", VERDICT_STUCK_INPUT, _STUCK)
    handle._tool_output_seen.add("c1")
    events = await _drain(handle, timeout=5.0)
    assert events[0].status is not None
    assert events[0].status.safe_retry is False


@pytest.mark.asyncio
async def test_platform_limited_flat_on_a_prompt_shaped_command_is_waiting_input_narrowed():
    """macOS/Windows: no stdin evidence, but the command is prompt-shaped, so the
    window narrows to the ordinary silence budget and the stall is W4."""
    wd = WatchdogSettings(tool_stall_suspect_secs=999.0, stale_window_secs=0.05, **_FAST)
    handle = _stalling(wd, "npm init", VERDICT_UNKNOWN, _PLATFORM_FLAT)

    events = await _drain(handle, timeout=5.0)

    assert [e.kind for e in events] == [EVENT_STRUCTURED_STATUS, EVENT_COMPLETE]
    assert events[0].status is not None
    assert events[0].status.wait_reason == WAIT_REASON_INPUT
    assert events[0].status.evidence.startswith("platform_limited+interactive_risk: ")
    assert events[1].stop_reason == STOP_REASON_TOOL_STALL


@pytest.mark.asyncio
async def test_platform_limited_flat_on_a_plain_command_keeps_the_build_scale_window():
    """A quiet build on macOS is bounded by the standard budget, not the
    narrowed one: inside the stale window nothing acts."""
    wd = WatchdogSettings(tool_stall_suspect_secs=999.0, stale_window_secs=0.05, **_FAST)
    handle = _stalling(wd, "long-build release > build.log 2>&1", VERDICT_UNKNOWN, _PLATFORM_FLAT)

    events = await _drain(handle, timeout=0.4)
    assert [e.kind for e in events] == [EVENT_COMPLETE]
    assert events[0].stop_reason == "timeout"  # the turn ceiling, not the watchdog


@pytest.mark.asyncio
async def test_platform_limited_flat_on_a_plain_command_is_still_bounded():
    """...but "alive" is never "forever": past the suspect window it is an
    opaque tool stall — no waiting_input status, ordinary recovery."""
    wd = WatchdogSettings(tool_stall_suspect_secs=0.05, stale_window_secs=999.0, **_FAST)
    handle = _stalling(wd, "long-build release > build.log 2>&1", VERDICT_UNKNOWN, _PLATFORM_FLAT)

    events = await _drain(handle, timeout=5.0)

    assert [e.kind for e in events] == [EVENT_COMPLETE]
    assert events[0].stop_reason == STOP_REASON_TOOL_STALL
    assert events[0].status is None


@pytest.mark.asyncio
async def test_platform_limited_flat_on_a_build_piped_to_cat_keeps_the_build_scale_window(
    manual_clock: ManualClock, monkeypatch: pytest.MonkeyPatch
):
    """``docker build . 2>&1 | cat`` reads flat on macOS while the daemon
    builds; ``cat`` reads the build's output, so nothing acts in the narrowed
    window and no waiting_input status is announced."""
    manual_clock.install(monkeypatch, session_handle_dispatch)
    monkeypatch.setattr(platform_compat, "awake_now", manual_clock.monotonic)
    wd = WatchdogSettings(  # flake-ok: virtual seconds on the installed ManualClock
        tool_stall_suspect_secs=999.0, stale_window_secs=0.05, **_FAST
    )
    handle = _stalling(
        wd, "docker build -t app . 2>&1 | cat", VERDICT_UNKNOWN, _PLATFORM_FLAT, clock=manual_clock
    )
    events = await _drain(handle, timeout=0.4)  # flake-ok: virtual-clock ceiling
    assert [(e.kind, e.stop_reason, e.status) for e in events] == [
        (EVENT_COMPLETE, "timeout", None)
    ]


@pytest.mark.asyncio
async def test_stuck_input_behind_a_pipe_to_cat_is_not_a_safe_retry(
    manual_clock: ManualClock, monkeypatch: pytest.MonkeyPatch
):
    """Linux: ``./deploy.sh | cat`` blocked on the script's own prompt. The
    producer is what waits, so ``cat`` being a viewer never makes it safe to
    replay."""
    manual_clock.install(monkeypatch, session_handle_dispatch)
    monkeypatch.setattr(platform_compat, "awake_now", manual_clock.monotonic)
    wd = WatchdogSettings(  # flake-ok: virtual seconds on the installed ManualClock
        tool_stall_suspect_secs=999.0, stale_window_secs=999.0, **_FAST
    )
    handle = _stalling(wd, "./deploy.sh | cat", VERDICT_STUCK_INPUT, _STUCK, clock=manual_clock)
    events = await _drain(handle, timeout=5.0)  # flake-ok: virtual-clock ceiling
    assert events[0].status is not None
    assert events[0].status.wait_reason == WAIT_REASON_INPUT
    assert events[0].status.safe_retry is False


@pytest.mark.asyncio
async def test_platform_limited_flat_at_a_database_prompt_is_waiting_input_narrowed(
    manual_clock: ManualClock, monkeypatch: pytest.MonkeyPatch
):
    """macOS/Windows: ``psql -h localhost -U postgres mydb`` sits at the SQL
    prompt; it is read as waiting for input at the ordinary silence window,
    not held for the build-scale one."""
    manual_clock.install(monkeypatch, session_handle_dispatch)
    monkeypatch.setattr(platform_compat, "awake_now", manual_clock.monotonic)
    wd = WatchdogSettings(  # flake-ok: virtual seconds on the installed ManualClock
        tool_stall_suspect_secs=999.0, stale_window_secs=0.05, **_FAST
    )
    handle = _stalling(
        wd,
        "psql -h localhost -U postgres mydb",
        VERDICT_UNKNOWN,
        _PLATFORM_FLAT,
        clock=manual_clock,
    )
    events = await _drain(handle, timeout=0.4)  # flake-ok: virtual-clock ceiling
    assert [e.kind for e in events] == [EVENT_STRUCTURED_STATUS, EVENT_COMPLETE]
    assert events[0].status is not None
    assert events[0].status.wait_reason == WAIT_REASON_INPUT
    assert events[1].stop_reason == STOP_REASON_TOOL_STALL


@pytest.mark.asyncio
async def test_a_live_database_prompt_on_linux_keeps_its_window(
    manual_clock: ManualClock, monkeypatch: pytest.MonkeyPatch
):
    """Linux: the ``/proc`` evidence decides, so the REPL class alone narrows
    nothing; a WORKING reading still runs to the turn's own ceiling."""
    manual_clock.install(monkeypatch, session_handle_dispatch)
    monkeypatch.setattr(platform_compat, "awake_now", manual_clock.monotonic)
    wd = WatchdogSettings(  # flake-ok: virtual seconds on the installed ManualClock
        tool_stall_suspect_secs=999.0, stale_window_secs=0.05, **_FAST
    )
    handle = _stalling(
        wd,
        "psql -h localhost -U postgres mydb",
        VERDICT_WORKING,
        "shell child 42 alive (cpu moved)",
        clock=manual_clock,
    )
    events = await _drain(handle, timeout=0.4)  # flake-ok: virtual-clock ceiling
    assert [(e.kind, e.stop_reason, e.status) for e in events] == [
        (EVENT_COMPLETE, "timeout", None)
    ]


@pytest.mark.asyncio
async def test_pager_risk_does_not_narrow_the_platform_limited_window():
    wd = WatchdogSettings(tool_stall_suspect_secs=999.0, stale_window_secs=0.05, **_FAST)
    handle = _stalling(wd, "git log --oneline", VERDICT_UNKNOWN, _PLATFORM_FLAT)
    events = await _drain(handle, timeout=0.4)
    assert [e.stop_reason for e in events] == ["timeout"]


@pytest.mark.asyncio
async def test_wait_policy_holds_the_turn_open_and_emits_the_status_once(
    manual_clock: ManualClock, monkeypatch: pytest.MonkeyPatch
):
    """``interactive_command_policy="wait"``: the status is yielded once, the
    call is NOT cancelled, nothing is answered, and the turn's own ceiling is
    the bound."""
    manual_clock.install(monkeypatch, session_handle_dispatch)
    monkeypatch.setattr(platform_compat, "awake_now", manual_clock.monotonic)
    wd = WatchdogSettings(
        tool_stall_suspect_secs=999.0,
        stale_window_secs=999.0,
        interactive_command_policy=INTERACTIVE_POLICY_WAIT,
        **_FAST,
    )
    handle = _stalling(wd, "ssh build-host uptime", VERDICT_STUCK_INPUT, _STUCK, clock=manual_clock)
    handle.cancel = AsyncMock()  # type: ignore[method-assign]

    collected = await _drain(handle, timeout=0.4)

    # One status, then the turn's own ceiling — never a tool-stall terminal.
    assert [e.kind for e in collected] == [EVENT_STRUCTURED_STATUS, EVENT_COMPLETE]
    assert collected[1].stop_reason == "timeout"
    assert collected[0].status is not None
    assert collected[0].status.wait_reason == WAIT_REASON_INPUT
    handle.cancel.assert_not_called()
    # Nothing was written to the backend: no auto-answer of any kind.
    handle._runtime.send_notification.assert_not_called()


@pytest.mark.asyncio
async def test_no_auto_answer_on_the_cancel_policy_either():
    """The only backend traffic on a classified stall is the session/cancel."""
    wd = WatchdogSettings(tool_stall_suspect_secs=999.0, stale_window_secs=999.0, **_FAST)
    handle = _stalling(wd, "apt-get install jq", VERDICT_STUCK_INPUT, _STUCK)
    handle.cancel = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda: handle._queue.put_nowait(_CANCELLED_ANSWER)
    )
    await _drain(handle, timeout=5.0)
    handle.cancel.assert_awaited_once()
    handle._runtime.send_notification.assert_not_called()
    handle._runtime.send_request.assert_not_called()


def test_tool_call_state_carries_the_risk_for_a_detached_consult():
    """A consult that outlives its dispatch reads the risk it was handed, never
    a re-derivation from a different command string."""
    state = ToolCallState(command="python", is_shell=True, interactive_risk=INTERACTIVE_REPL)
    assert state.interactive_risk == INTERACTIVE_REPL
    assert ToolCallState().interactive_risk == INTERACTIVE_NONE
