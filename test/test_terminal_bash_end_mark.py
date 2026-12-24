"""How a Run in terminal tab's own Bash marks the end of each command.

The state table below is the one in ``crew-mode.md`` ("When a run has ended"): the kind
of command, whether our mark came, whether the shell writes bracketed-paste marks (Bash
5.1+) and whether the prompt hook was lost. One half feeds the marks through the real
transport with a scripted terminal; the other drives this host's real Bash.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from terminal_handler_helpers import _clear_enabled_cache, _make_app  # noqa: F401 -- a fixture

from kiro_crew import crewmate_prompts
from kiro_crew.dashboard import mate_user_actions
from kiro_crew.dashboard import terminal_run_output as tro
from kiro_crew.dashboard.handlers import terminal
from kiro_crew.dashboard.handlers.terminal_session import PASTE_OFF, PASTE_ON, _TerminalSession
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, finished

ID = "c0ffee00" * 4


def _mark(status: int | None = 0, *, bg: bool = False, id_: str = ID) -> bytes:
    code = b"" if status is None else b"%d" % status
    return b"\x1b]133;D;%s;aid=%s%s\x07" % (code, id_.encode(), b";bg=7" if bg else b"")


def _shown(script: str) -> bytes:
    """*script* as the shell writes it: ``{0}`` our mark with that status, ``{?}`` with none, ``{0bg}`` one
    that left a job, ``{on}``/``{off}`` the line editor's paste marks."""
    out = b""
    for i, piece in enumerate(script.replace("\n", "\r\n").replace("}", "{").split("{")):
        if i % 2 == 0:
            out += piece.encode()
        elif piece in ("on", "off"):
            out += PASTE_ON if piece == "on" else PASTE_OFF
        elif piece == "?":
            out += _mark(None)
        else:
            out += _mark(int(piece.removesuffix("bg")), bg=piece.endswith("bg"))
    return out


@pytest.fixture
def instant(monkeypatch):
    """Every wait is zero, and the shell is in front reading as its paste marks say."""
    monkeypatch.setattr(tro, "platform_compat", SimpleNamespace(IS_POSIX=True))
    for name in ("_POLL_SECONDS", "_SLOW_POLL_SECONDS", "_QUIET_SECONDS", "WATCH_SECONDS"):
        monkeypatch.setattr(tro, name, 0)
    monkeypatch.setattr(tro, "_shell_in_front", lambda sess: True)


async def _tab(sent: str = "") -> _TerminalSession:
    sess = _TerminalSession("t", 7, proc=SimpleNamespace(pid=UNALLOCATABLE_PID, returncode=None))
    sess.shell, sess.end_mark_token, sess.end_mark_id = "/bin/bash", "t0k", ID
    sess.shell_ready = True
    await terminal._record_and_forward_terminal_output(sess, b"me@host:~$ ")
    if sent:
        await _send(sess, sent)
    return sess


async def _send(sess: _TerminalSession, text: str) -> None:
    ws = MagicMock()
    sess.ws = ws
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(terminal, "_write_all", lambda *_: None)
        assert await terminal._write_terminal_input(sess, ws, text.encode())
    sess.ws = None


async def _run(sess: _TerminalSession, command: str, monkeypatch) -> tro.RunOutput:
    # A line editor reads whenever the last thing the shell wrote is its prompt.
    monkeypatch.setattr(tro, "_run_editor_open", lambda s: s.scrollback.endswith(b"$ "))
    out = await tro.collect(sess, command=command, wait=0, still_running=lambda _: True)
    assert out is not None
    return out


LOOP3 = "for i in 1 2\ndo echo $i\ndone"
P = "me@host:~$ "

#: (kind, command, what the shell writes after it) -> (ended, exit code, background, output)
TABLE = [
    # One line: the first mark ends it, whatever the command is and whatever the Bash.
    ("plain", "ls", "ls\n{off}a\n{0}{on}" + P, (True, 0, False, "a")),
    ("plain, old bash", "ls", "ls\na\n{0}" + P, (True, 0, False, "a")),
    ("fails", "false", "false\n{off}{1}{on}" + P, (True, 1, False, "")),
    ("loop", "for i in 1; do echo $i; done", "x\n{off}1\n{3}{on}" + P, (True, 3, False, "1")),
    ("$(...)", "echo $(date)", "echo $(date)\nnow\n{0}" + P, (True, 0, False, "now")),
    ("comment", "ls # all", "ls # all\n{off}a\n{0}{on}" + P, (True, 0, False, "a")),
    ("read", "read x", "read x\n{off}yes\n{0}{on}" + P, (True, 0, False, "yes")),
    ("no prompt after it yet", "ls", "ls\n{off}a\n{0}", (True, 0, False, "a")),
    (
        "output that looks like the prompt",
        "x",
        f"x\n{{off}}{P}\n{{0}}{{on}}{P}",
        (True, 0, False, P),
    ),
    (
        "status unknown",
        "x",
        f"x\n{{off}}\x1b]133;D;0\x07{P}\n{{?}}{{on}}{P}",
        (True, None, False, P),
    ),
    (
        "late output",
        "x > >(tee l)",
        f"x\n{{off}}{{2}}{{on}}{P}a\nb\n",
        (True, 2, False, "a\nb"),
    ),
    (
        "a job's own output",
        "s &",
        f"s &\n{{off}}[1] 7\n{{0bg}}{{on}}{P}a\nb\n",
        (True, 0, True, "[1] 7"),
    ),
    ("one late line", "x > >(cat)", f"x\n{{off}}{{2}}{{on}}{P}a\n", (True, 2, False, "a")),
    ("cd", "cd /x", "cd /x\n{off}{0}{on}me@host:/x$ ", (True, 0, False, "")),
    # A prompt hook's job, which this run did not start.
    ("a hook's job", "false", "false\n{off}{1bg}{on}" + P, (True, 1, False, "")),
    # It asks, or runs on: no mark, so nothing has ended.
    ("read -e asks", "read -e x", "read -e x\n{off}{on}" + P, (False, None, False, None)),
    ("unfinished loop", "for i in 1", "for i in 1\n{off}{on}> ", (False, None, False, None)),
    ("still running", "sleep 9 $(x)", "sleep 9 $(x)\n{off}", (False, None, False, None)),
    # Several lines.
    (
        "block, a mark a line",
        "ls\n# all\nfalse",
        "ls\n{off}a\n{0}{on}$ # all\n{off}{0}{on}$ false\n{off}{1}{on}" + P,
        (True, 1, False, "a"),
    ),
    ("block, old bash", "a\nb", f"a\n1\n{{0}}{P}b\n2\n{{0}}{P}", (True, 0, False, f"1\n{P}b\n2")),
    ("block, mid way", "a\nb $(c)", "a\n{off}1\n{0}{on}$ b\n{off}2\n", (False, None, False, None)),
    (
        "loop over lines",
        LOOP3,
        "for\n{off}{on}> do\n{off}{on}> done\n{off}1\n2\n{0}{on}" + P,
        (True, 0, False, "1\n2"),
    ),
    # The limit: an old Bash has no paste marks to say that it reads a new line.
    (
        "loop over lines, old bash",
        LOOP3,
        "for\n> do\n> done\n1\n2\n{0}" + P,
        (False, None, False, None),
    ),
    (
        "block ends in read -e",
        "a\nread -e x",
        "a\n{off}1\n{0}{on}$ read\n{off}{on}",
        (False, None, False, None),
    ),
    (
        "block ends in read -e, old",
        "a\nread -e x",
        f"a\n1\n{{0}}{P}read -e x\n",
        (False, None, False, None),
    ),
    ("read takes the next line", "read x\nls", "read x\n{off}{0}{on}" + P, (True, 0, False, "")),
    # A job left in the background.
    ("cmd &", "sleep 9 &", "sleep 9 &\n{off}[1] 7\n{0bg}{on}" + P, (True, 0, True, "[1] 7")),
    (
        "cmd & in a block",
        "s &\nls",
        "s &\n{off}[1] 7\n{0bg}{on}$ ls\n{off}a\n{0bg}{on}" + P,
        (True, 0, True, "[1] 7\na"),
    ),
    # The shell sees no job, so none is told.
    ("(cmd &)", "(sleep 9 &)", "(sleep 9 &)\n{off}{0}{on}" + P, (True, 0, False, "")),
    (
        "cmd &, then wait",
        "s &\nwait",
        "s &\n{off}[1] 7\n{0bg}{on}$ wait\n{off}{1}{on}" + P,
        (True, 1, False, "[1] 7"),
    ),
    # Bash takes a line at CR and at LF: the first command's mark is not the block's.
    (
        "CRLF block, mid way",
        "a\r\nb $(c)",
        "a\n{off}1\n{0}{on}$ \n{off}{0}{on}$ b\n{off}",
        (False, None, False, None),
    ),
    ("cmd & wait", "sleep 1 & wait", "x\n{off}[1] 7\n{0}{on}" + P, (True, 0, False, "[1] 7")),
    # No mark of ours, the hook was lost: today's rule, by the prompt.
    ("lost hook, plain", "ls", "ls\n{off}a\n{on}" + P, (True, None, False, "a")),
    (
        "lost hook, loop",
        "for i in 1; do ls; done",
        "x\n{off}a\n{on}" + P,
        (False, None, False, None),
    ),
    (
        "hook lost mid block",
        "a\nb",
        "a\n{off}1\n{0}{on}$ b\n{off}2\n{on}" + P,
        (True, None, False, "1\n2"),
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command,shown,want", [row[1:] for row in TABLE], ids=[r[0] for r in TABLE]
)
async def test_when_a_run_has_ended(instant, monkeypatch, command, shown, want):
    sess = await _tab(command + "\n")
    await terminal._record_and_forward_terminal_output(sess, _shown(shown))
    out = await _run(sess, command, monkeypatch)
    ended, code, background, text = want
    assert (out.done, out.exit_code, out.background) == (ended, code, background)
    if text is not None:
        assert out.text == text.rstrip()
    assert ID not in out.text and ID.encode() not in sess.scrollback


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", range(1, len(_mark(7))))
async def test_a_mark_split_over_two_reads_is_still_taken_out(cut):
    sess = await _tab("ls\n")
    whole = b"a" + _mark(7) + b"b"
    await terminal._record_and_forward_terminal_output(sess, whole[: 1 + cut])
    await terminal._record_and_forward_terminal_output(sess, whole[1 + cut :])
    assert sess.scrollback.endswith(b"$ ab") and sess.run_end == (sess.output_bytes - 1, 7)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "printed",
    [_mark(0, id_="iterm-7"), b"\x1b]133;D;0\x07", b"\x1b[31mred\x1b", b"\x1b]133;D;" + b"9" * 120],
)
async def test_what_is_not_our_mark_stays_and_ends_nothing(instant, monkeypatch, printed):
    """A recording, another tool's mark, any other escape: the bytes reach the client."""
    sess = await _tab("cat $(x)\n")
    await terminal._record_and_forward_terminal_output(sess, b"cat\r\n" + printed)
    await terminal._record_and_forward_terminal_output(sess, b".")
    assert sess.scrollback.endswith(printed + b".")
    assert sess.run_end is None and not (await _run(sess, "cat $(x)", monkeypatch)).done


@pytest.mark.asyncio
async def test_output_past_the_scrollback_still_ends(instant, monkeypatch):
    """The mark is counted as it is read, so no output pushes the end out."""
    sess = await _tab("seq 30000\n")
    await terminal._record_and_forward_terminal_output(
        sess, b"1\r\n" * 40000 + _shown("{0}{on}" + P)
    )
    out = await _run(sess, "seq 30000", monkeypatch)
    assert out.done and out.exit_code == 0 and out.cut


@pytest.mark.asyncio
async def test_the_wait_for_quiet_begins_at_the_mark(instant, monkeypatch):
    """A long silent command: its mark comes alone, and its reader's output after it."""
    now = iter(range(100))
    monkeypatch.setattr(tro, "_QUIET_SECONDS", 5)
    monkeypatch.setattr(
        tro,
        "asyncio",
        SimpleNamespace(
            get_running_loop=lambda: SimpleNamespace(time=lambda: next(now)),
            sleep=(tick := MagicMock()),
        ),
    )
    sess = await _tab("x > >(cat)\n")
    record = terminal._record_and_forward_terminal_output
    await record(sess, _shown("x\n{off}"))
    looks = 0

    async def later(_seconds):
        nonlocal looks
        looks += 1
        if looks == 10:
            await record(sess, _shown("{0}"))
        if looks == 11:
            await record(sess, _shown("{on}" + P + "late\n"))

    tick.side_effect = later
    monkeypatch.setattr(tro, "_run_editor_open", lambda _: False)
    out = await tro.collect(sess, command="x > >(cat)", wait=90, still_running=lambda _: True)
    assert out is not None and (out.done, out.text) == (True, "late")


@pytest.mark.asyncio
async def test_what_is_typed_later_is_not_the_runs(instant, monkeypatch):
    sess = await _tab("ls\n")
    await terminal._record_and_forward_terminal_output(sess, _shown("ls\n{off}a\n{0}{on}" + P))
    await _send(sess, "secret\n")
    await terminal._record_and_forward_terminal_output(
        sess, _shown("secret\n{off}b\n{127}{on}" + P)
    )
    out = await _run(sess, "ls", monkeypatch)
    assert (out.done, out.interrupted, out.exit_code, out.text) == (True, False, 0, "a")


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", [True, False])
async def test_a_flood_after_the_run_does_not_push_its_output_out(instant, monkeypatch, typed):
    """The person's next command, or a job the run left behind."""
    mark = "{0}" if typed else "[1] 7\n{0bg}"
    sess = await _tab("ls\n")
    await terminal._record_and_forward_terminal_output(
        sess, _shown("ls\n{off}a\n" + mark + "{on}" + P)
    )
    if typed:
        await _send(sess, "yes\n")
    await terminal._record_and_forward_terminal_output(sess, b"y\r\n" * 40000)
    assert (await _run(sess, "ls", monkeypatch)).text.splitlines()[0] == "a"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command,before,reading,after",
    [
        # `echo "hi!"` in an old Bash: "event not found", and the prompt with no mark.
        ("echo x!y", "x\n{off}event not found\n{on}" + P, True, "{0}"),
        # The last of several lines cannot be told from what was typed ahead.
        ("a\nb $(c)", "a\n", False, "{0}{0}{1}"),
        # `read -e` as the last line: its answer looks like a new command.
        ("a\nread -e x", "a\n{off}{0}{on}$ read\n{off}{on}", True, "{0}"),
    ],
)
async def test_a_mark_that_may_be_a_later_commands_ends_nothing(
    instant, monkeypatch, command, before, reading, after
):
    monkeypatch.setattr(terminal, "run_editor_open", lambda _: reading)
    sess = await _tab(command + "\n")
    await terminal._record_and_forward_terminal_output(sess, _shown(before))
    await _send(sess, "true\n")
    await terminal._record_and_forward_terminal_output(sess, _shown("true\n" + after + P))
    assert not (await _run(sess, command, monkeypatch)).done


@pytest.mark.asyncio
async def test_a_mark_in_the_same_read_as_readiness_is_taken_out():
    sess = _TerminalSession("t", 7)
    sess.end_mark_token, sess.ready_marker = "t0k", b"<ready>"
    said = b"\x1b]697;KiroCrewEnd;t0k;%s\x07<ready>P$ " % (b"a" * 32)
    await terminal._record_and_forward_terminal_output(sess, said + _mark(id_="a" * 32) + b"P$ ")
    assert sess.shell_ready and bytes(sess.scrollback) == b"<ready>P$ P$ "


@pytest.mark.asyncio
async def test_an_answer_typed_into_the_run_keeps_what_followed_private(instant, monkeypatch):
    sess = await _tab("./setup $(x)\n")
    await terminal._record_and_forward_terminal_output(sess, b"setup\r\nName? ")
    await _send(sess, "me\n")
    await terminal._record_and_forward_terminal_output(sess, _shown("me\nhi me\n{0}" + P))
    out = await _run(sess, "./setup $(x)", monkeypatch)
    assert (out.done, out.interrupted, out.exit_code) == (True, True, 0)
    assert "hi me" not in out.text and "Name?" in out.text


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["148", "?", "0"])
async def test_ctrl_z_ends_nothing_whatever_the_status(instant, monkeypatch, status):
    """`x; echo y` goes on to the echo, and `! x` turns the status round."""
    sess = await _tab("vi $(x)\n")
    await terminal._record_and_forward_terminal_output(sess, b"vi\r\n")
    await _send(sess, "\x1a")
    await terminal._record_and_forward_terminal_output(sess, _shown("{%s}" % status + P))
    # A later command's mark is not the suspended one's end either.
    await terminal._record_and_forward_terminal_output(sess, _shown("ls\n{0}" + P))
    assert (await _run(sess, "vi $(x)", monkeypatch)).done is False


@pytest.mark.asyncio
@pytest.mark.parametrize("marks,done", [("{0}", False), ("{0}{on}", True)])
async def test_later_commands_never_finish_an_older_run(instant, monkeypatch, marks, done):
    """A loop over lines whose end an old Bash cannot show: the user goes on in the tab."""
    monkeypatch.setattr(terminal, "run_editor_open", bool)
    sess = await _tab(LOOP3 + "\n")
    await terminal._record_and_forward_terminal_output(sess, _shown("x\n{off}1\n" + marks + P))
    for _ in range(4):
        await _send(sess, "ls\n")
        await terminal._record_and_forward_terminal_output(sess, _shown("ls\n{off}b\n{5}" + P))
    out = await _run(sess, LOOP3, monkeypatch)
    assert out.done is done
    if done:
        assert (out.exit_code, out.text) == (0, "1")


@pytest.mark.asyncio
async def test_the_shell_says_its_id_once_and_only_before_it_is_ready():
    sess = _TerminalSession("t", 7)
    sess.end_mark_token, sess.ready_marker = "t0k", b"<ready>"
    said = b"\x1b]697;KiroCrewEnd;t0k;%s\x07"
    whole = b"hi" + said % (b"a" * 32) + b"<ready>P$ "
    for at in range(0, len(whole), 5):
        await terminal._record_and_forward_terminal_output(sess, whole[at : at + 5])
    assert sess.shell_ready and sess.end_mark_id == "a" * 32
    assert bytes(sess.scrollback) == b"hi<ready>P$ "
    # Not even in the read that brings readiness.
    again = _TerminalSession("t", 7)
    again.end_mark_token, again.ready_marker = "t0k", b"<ready>"
    await terminal._record_and_forward_terminal_output(again, whole + said % (b"b" * 32))
    assert again.end_mark_id == ""
    # Nor when readiness is split over two reads.
    split = _TerminalSession("t", 7)
    split.end_mark_token, split.ready_marker = "t0k", b"<ready>"
    await terminal._record_and_forward_terminal_output(split, said % (b"a" * 32) + b"<rea")
    await terminal._record_and_forward_terminal_output(split, b"dy>" + said % (b"b" * 32))
    assert split.shell_ready and split.end_mark_id == ""
    # A second word is another's: from here on no mark is trusted.
    await terminal._record_and_forward_terminal_output(
        sess, said % (b"b" * 32) + _mark(id_="b" * 32)
    )
    assert sess.end_mark_id == "" and b"KiroCrewEnd" not in sess.scrollback


def test_a_background_job_never_reads_as_finished():
    note = tro.RunOutput("[1] 7", 0, True, 1.0, False, background=True).as_note()
    for extra in ({}, {"interrupted": True}):
        line = mate_user_actions.terminal_line(
            mate_user_actions.TERMINAL_RAN,
            source="composer",
            reason="",
            command="sleep 9 &",
            output={**note, **extra},
        )
        assert crewmate_prompts.text("user_action.terminal_status_background") in line
        assert "finished" not in line and "exit code" not in line


# -- this host's real Bash ------------------------------------------------------------

BASH = shutil.which("bash")
real_bash = pytest.mark.skipif(
    terminal.platform_compat.IS_WINDOWS or not BASH, reason="needs a POSIX Bash"
)


class _Tab:
    """One terminal tab with a real login Bash, through the real WebSocket route."""

    def __init__(self, ws, registry):
        self.ws, self.registry, self.seen = ws, registry, bytearray()

    @property
    def sess(self) -> _TerminalSession:
        return self.registry["t"]

    async def pump(self) -> None:
        async for msg in self.ws:
            if msg.type.name == "BINARY":
                self.seen.extend(msg.data)

    async def run(self, command: str, then: str = "") -> tro.RunOutput:
        await self.ws.send_bytes(command.encode() + b"\n")
        await async_wait_until(lambda: self.sess.run_output_from is not None)
        if then:
            await self.ws.send_bytes(then.encode())
        out = await finished(
            tro.collect(self.sess, command=command, still_running=lambda _: True), command
        )
        assert out is not None
        return out


@pytest.fixture
def real_tab(monkeypatch, tmp_path):
    from contextlib import asynccontextmanager

    from aiohttp.test_utils import TestClient, TestServer

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"dashboard": {"terminal": {"enabled": True, "shell": "bash"}}}))
    monkeypatch.setattr(terminal, "config_path", lambda: cfg)
    monkeypatch.setattr(terminal, "_sel", lambda: MagicMock())
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HISTFILE", str(tmp_path / ".bash_history"))
    monkeypatch.setenv("SHELL", BASH or "")
    monkeypatch.delenv("PROMPT_COMMAND", raising=False)

    @asynccontextmanager
    async def open_tab(profile: str = ""):
        (tmp_path / ".bash_profile").write_text(f"PS1='P$ '\n{profile}\n")
        registry: dict = {}
        async with TestClient(TestServer(_make_app(registry=registry))) as client:
            async with client.ws_connect("/api/ws/terminal/t") as ws:
                tab = _Tab(ws, registry)
                tab.client = client
                pump = asyncio.create_task(tab.pump())
                try:
                    await async_wait_until(lambda: registry.get("t") and registry["t"].shell_ready)
                    yield tab
                finally:
                    pump.cancel()
                    if (sess := registry.get("t")) is not None:
                        await terminal._kill_session(sess)

    return open_tab


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command,code,text",
    [
        ("for i in 1 2; do echo $i; done", 0, "1\n2"),
        ("echo $(echo hi) # said", 0, "hi"),
        ("echo a\n# note\n(exit 7)", 7, "a"),
        ("echo $[1+1]; exit_with() { return 9; }; exit_with", 9, "2"),
        ("sleep 60 & echo", 0, None),
    ],
)
async def test_real_bash_marks_the_end_with_its_status(real_tab, command, code, text):
    async with real_tab() as tab:
        out = await tab.run(command)
        assert (out.done, out.exit_code, out.background) == (True, code, "&" in command)
        if text is not None:
            # A Bash with no paste marks can leave a second echo of the command in front.
            assert set(text.splitlines()) <= set(out.text.splitlines())
        # The id is in no byte a client or a chat gets.
        assert tab.sess.end_mark_id and tab.sess.end_mark_id.encode() not in tab.seen
        assert len(tab.sess.end_mark_id) == 32 and b"KiroCrewEnd" not in tab.seen


@real_bash
@pytest.mark.asyncio
async def test_only_the_runs_own_jobs_count(real_tab):
    """Not one the profile started, once the run has waited for its own."""
    async with real_tab("sleep 60 &") as tab:
        out = await tab.run("true &\nwait $!\n(exit 3)")
        assert (out.exit_code, out.background) == (3, False)


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile,command",
    [
        ("", "sh -c 'echo first; exit 3' > >(sleep 0.1; cat; echo last)"),
        ("", "(echo first; exit 3) 2>&1 > >(sleep 0.1; cat; echo last)"),
        ("exec > >(cat)", "echo first; echo last; (exit 3)"),
    ],
    ids=["program", "subshell", "the shell itself"],
)
async def test_output_that_comes_after_the_mark_is_kept(real_tab, profile, command):
    async with real_tab(profile) as tab:
        out = await tab.run(command)
        assert (out.done, out.exit_code, out.background) == (True, 3, False)
        assert out.text.splitlines()[-1].endswith("last") and "first" in out.text


@real_bash
@pytest.mark.asyncio
async def test_a_finished_process_substitution_is_no_job(real_tab):
    async with real_tab() as tab:
        out = await tab.run("cat <(echo hi); (exit 3)")
        assert (out.exit_code, out.background) == (3, False) and "hi" in out.text


@real_bash
@pytest.mark.asyncio
async def test_real_bash_read_ends_once_it_is_answered(real_tab):
    async with real_tab() as tab:
        out = await tab.run("read -r x; echo got", then="yes\n")
        assert out.done and out.interrupted and out.exit_code == 0 and "got" not in out.text


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile",
    [
        "",
        "set -u",
        "set -a",
        "IFS=0",
        'PROMPT_COMMAND="$PROMPT_COMMAND; echo SAW=\\$?"',
        'PROMPT_COMMAND="$PROMPT_COMMAND; :"',
        "PROMPT_COMMAND+=(:)",
        "set -x",
        "trap 'true \"$_\"' DEBUG",
    ],
)
async def test_the_mark_changes_nothing_the_user_has(real_tab, profile):
    """Its status, ``$_``, ``PIPESTATUS``, history and environment, under the settings and
    profile additions that could break it; and a nested Bash writes no mark."""
    probe = (
        "(exit 5)\n"
        'echo "S=$?"\n'
        "false | true\n"
        'echo "PIPE=${PIPESTATUS[@]}"\n'
        "echo word >/dev/null\n"
        'echo "LAST=$_"\n'
        'echo "ENV=$(env | grep -cE "^(BASH_FUNC_)?_(kirocrew|KIROCREW)")"\n'
        'echo "PROC=$(tr "\\0" "\\n" 2>/dev/null </proc/$$/environ | grep -c "$_kirocrew_id")"\n'
        "bash --norc -ic 'echo \"IN=[${_KIROCREW_PROMPT-}]\"' 2>/dev/null\n"
        'echo "HIST=$(history | grep -c "[_]kirocrew_end \\"")"\n'
        "(exit 6)"
    )
    async with real_tab(profile) as tab:
        out = await tab.run(probe)
        assert (out.done, out.exit_code) == (True, 6)
        # Bash 3.2 lets any DEBUG trap change PIPESTATUS, with or without our line.
        pipe = "S=5" if "DEBUG" in profile else "PIPE=1 0"
        for want in ("S=5", pipe, "LAST=word", "ENV=0", "PROC=0", "IN=[]", "HIST=0"):
            assert want in out.text.splitlines(), (want, out.text)
        assert ("SAW=" not in profile) or "SAW=5" in out.text
        assert "_kirocrew_end" not in out.text


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kept,code", [("STARSHIP_CMD_STATUS", 5), ("__bp_last_ret_value", 5), ("x", None)]
)
async def test_a_tool_that_wraps_the_prompt_line_never_makes_a_failure_a_success(
    real_tab, kept, code
):
    """As starship 1.27 does: it keeps the status, then runs ours after a ``[[``."""
    wrap = (
        'OURS="$PROMPT_COMMAND"\n'
        f'tool() {{ {kept}=$?; if [[ -n "$OURS" ]]; then eval "$OURS"; fi; }}\n'
        "PROMPT_COMMAND=tool"
    )
    async with real_tab(wrap) as tab:
        out = await tab.run("(exit 5)")
        assert (out.done, out.exit_code) == (True, code)


@real_bash
@pytest.mark.asyncio
async def test_the_marks_never_reach_a_file_the_shell_writes_to(real_tab, tmp_path):
    async with real_tab() as tab:
        await tab.ws.send_bytes(f"exec 3>&1 >{tmp_path}/out\nprintf hello\n".encode())
        await tab.ws.send_bytes(b"exec >&3\necho ba''ck\n")
        await async_wait_until(lambda: b"back" in tab.seen)
        assert (tmp_path / "out").read_bytes() == b"hello"


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize("tail", ["", '; echo "SAW=$?"'])
async def test_an_err_trap_fires_only_for_the_users_own_failures(real_tab, tail):
    profile = f"PROMPT_COMMAND=\"$PROMPT_COMMAND\"'{tail}'\ntrap 'echo TRAPPED' ERR"
    async with real_tab(profile) as tab:
        out = await tab.run("! true\nfalse")
        assert out.exit_code == 1 and out.text.count("TRAPPED") == 1, out.text


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile,command,code",
    [
        ("readonly r=42 s=43 j=44 b=45", "false", 1),
        ("readonly _kirocrew_id=7", "echo hi", None),
        ("readonly _kirocrew_r=42", "echo hi", None),
        ("set -u; trap 'echo REAPED' CHLD", ":", 0),
        ("set -eE", "! true", 1),
        ("set -e; PATH=/nowhere", "echo hi", None),
        # No mark where the user would notice it.
        ("set -T; trap 'echo RETURNED' RETURN", "echo hi", None),
        ("exec 9>trace; BASH_XTRACEFD=9; set -x", "echo hi", None),
        ("later() { exec 9>trace; BASH_XTRACEFD=9; set -x; }", "later", None),
    ],
)
async def test_the_shells_own_settings_win(real_tab, tmp_path, profile, command, code):
    async with real_tab(f"cd {tmp_path}\n{profile}") as tab:
        out = await tab.run(command)
        assert out.done and out.exit_code == code, out
        assert "RETURNED" not in out.text and "REAPED" not in out.text
        assert tab.seen.count(b"KiroCrewReady") == 1
        trace = tmp_path / "trace"
        made = tab.sess.end_mark_id.encode()
        assert not (made and trace.exists()) or made not in trace.read_bytes()


@real_bash
@pytest.mark.asyncio
async def test_a_nested_bash_hands_the_status_to_an_inherited_hook(real_tab, monkeypatch):
    monkeypatch.setenv("PROMPT_COMMAND", 'echo "SAW=$?"')
    async with real_tab() as tab:
        out = await tab.run("printf '(exit 5)\\nexit 6\\n' | bash --norc -i 2>&1")
        assert "SAW=5" in out.text and out.exit_code == 6
        assert "aid=" not in out.text


#: What a program that knows of the marks prints from a profile. It takes the token from
#: the environment, as only a program the profile starts can.
PLANT = """
t=$(env | sed -n 's/.*KiroCrewEnd;\\([0-9a-f]*\\);.*/\\1/p' | head -1)
id=0123456789abcdef0123456789abcdef
say() { printf '\\033]697;KiroCrewEnd;%s;%s\\007' "$t" "$id"; }
ready() { printf '\\033]697;KiroCrewReady;%s\\007' "$t"; }
"""


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile,trusted",
    [
        # By accident: a recording of another tab, the environment, the hook's own text.
        ("cat other-tab; env; declare -p _KIROCREW_PROMPT; set", True),
        # On purpose: its own id before the shell's, which then replaces it.
        (PLANT + 'test -n "$t" && say && echo PLANTED', True),
        # And the shell's readiness too: the shell's own word then contradicts it.
        (PLANT + 'test -n "$t" && say && ready && echo PLANTED; sleep 0.5', False),
    ],
    ids=["accident", "own id", "own id and ready"],
)
async def test_no_profile_can_plant_an_id(real_tab, tmp_path, profile, trusted):
    """A mark with a planted id ends nothing: `sleep` is still running when it comes.

    Without a trusted id the prompt decides, and no exit code is known.
    """
    planted = b"0123456789abcdef" * 2
    (tmp_path / "other-tab").write_bytes(
        b"\x1b]697;KiroCrewEnd;%s;%s\x07\x1b]697;KiroCrewReady;%s\x07"
        % (b"ab" * 16, planted, b"ab" * 16)
    )
    async with real_tab(f"cd {tmp_path}\n{profile}") as tab:
        await async_wait_until(lambda: tab.seen.endswith(b"P$ "))
        assert ("PLANT" not in profile) or b"PLANTED" in tab.seen
        assert bool(tab.sess.end_mark_id) is trusted
        assert tab.sess.end_mark_id.encode() != planted
        fake = "printf '\\033]133;D;0;aid=%s\\007' " + planted.decode()
        out = await tab.run(f"{fake}; sleep 0.7; echo late; false")
        assert out.done and out.text.endswith("late")
        assert out.exit_code == (1 if trusted else None)


@real_bash
@pytest.mark.asyncio
async def test_without_a_random_source_there_are_no_marks(real_tab, tmp_path):
    (tmp_path / "od").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "od").chmod(0o755)
    async with real_tab(f"PATH={tmp_path}:$PATH") as tab:
        out = await tab.run("echo hi")
        assert tab.sess.end_mark_id == "" and b"KiroCrewEnd" not in tab.seen
        assert (out.done, out.exit_code, out.text.splitlines()[-1]) == (True, None, "hi")


@real_bash
@pytest.mark.asyncio
async def test_exec_bash_drops_the_marks(real_tab):
    async with real_tab() as tab:
        tab.sess.run_output_from = None
        await tab.ws.send_bytes(b"exec bash --norc\n")
        await async_wait_until(lambda: b"bash-" in tab.seen)
        await tab.ws.send_bytes(b'echo "ID=[${_kirocrew_id-}]"\n')
        await async_wait_until(lambda: b"ID=[]" in tab.seen)
        assert tab.sess.run_end is None and tab.sess.run_marks == 0


@real_bash
@pytest.mark.asyncio
async def test_a_reconnect_keeps_the_marks_and_replays_none(real_tab):
    async with real_tab() as tab:
        await tab.ws.send_bytes(b"")
        async with tab.client.ws_connect("/api/ws/terminal/t") as again:
            tab.ws, seen = again, tab.sess.end_mark_id.encode()
            pump = asyncio.create_task(tab.pump())
            out = await tab.run("for i in 1; do echo $i; done; (exit 4)")
            pump.cancel()
            assert (out.done, out.exit_code, out.text.splitlines()[-1]) == (True, 4, "1")
            assert len(seen) == 32 and seen not in tab.seen


@real_bash
@pytest.mark.asyncio
async def test_a_gateway_started_from_a_dock_tab_gets_one_mark_a_line(real_tab, monkeypatch):
    monkeypatch.setenv("PROMPT_COMMAND", f"{terminal._PROMPT_LINE}; :")
    async with real_tab() as tab:
        out = await tab.run("echo a\nsleep 1\n(exit 3)")
        assert (out.done, out.exit_code, tab.sess.run_marks) == (True, 3, 3)


@real_bash
@pytest.mark.asyncio
async def test_a_lost_hook_falls_back_to_the_prompt(real_tab):
    """The run takes the hook away itself: the plain rule ends it, with no exit code."""
    async with real_tab("drop() { PROMPT_COMMAND=:; echo dropped; }") as tab:
        out = await tab.run("drop")
        assert (out.done, out.exit_code, out.text.splitlines()[-1]) == (True, None, "dropped")
