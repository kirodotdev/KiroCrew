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
import signal
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from terminal_handler_helpers import _clear_enabled_cache, _make_app  # noqa: F401 -- a fixture

from kiro_crew.dashboard import terminal_run_output as tro
from kiro_crew.dashboard.handlers import terminal
from kiro_crew.dashboard.handlers.terminal_session import PASTE_OFF, PASTE_ON, _TerminalSession
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, finished

ID = "c0ffee00" * 4


def _mark(status: int | None = 0, *, id_: str = ID) -> bytes:
    code = b"" if status is None else b"%d" % status
    return b"\x1b]133;D;%s;aid=%s\x07" % (code, id_.encode())


def _shown(script: str) -> bytes:
    """*script* as the shell writes it: ``{0}`` our mark with that status, ``{?}`` with
    none, ``{on}``/``{off}`` the line editor's paste marks."""
    out = b""
    for i, piece in enumerate(script.replace("\n", "\r\n").replace("}", "{").split("{")):
        if i % 2 == 0:
            out += piece.encode()
        elif piece in ("on", "off"):
            out += PASTE_ON if piece == "on" else PASTE_OFF
        elif piece == "?":
            out += _mark(None)
        else:
            out += _mark(int(piece))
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


#: Windows has none of them.
STOPS = [
    pytest.param(name, marks=pytest.mark.skipif(not hasattr(signal, name), reason=f"no {name}"))
    for name in ("SIGSTOP", "SIGTSTP", "SIGTTIN", "SIGTTOU")
]
LOOP3 = "for i in 1 2\ndo echo $i\ndone"
P = "me@host:~$ "

#: (kind, command, what the shell writes after it) -> (ended, exit code, output)
TABLE = [
    # One line: the first mark ends it, whatever the command is and whatever the Bash.
    ("plain", "ls", "ls\n{off}a\n{0}{on}" + P, (True, 0, "a")),
    ("plain, old bash", "ls", "ls\na\n{0}" + P, (True, 0, "a")),
    ("fails", "false", "false\n{off}{1}{on}" + P, (True, 1, "")),
    ("loop", "for i in 1; do echo $i; done", "x\n{off}1\n{3}{on}" + P, (True, 3, "1")),
    ("$(...)", "echo $(date)", "echo $(date)\nnow\n{0}" + P, (True, 0, "now")),
    ("comment", "ls # all", "ls # all\n{off}a\n{0}{on}" + P, (True, 0, "a")),
    ("read", "read x", "read x\n{off}yes\n{0}{on}" + P, (True, 0, "yes")),
    ("no prompt after it yet", "ls", "ls\n{off}a\n{0}", (True, 0, "a")),
    (
        "output that looks like the prompt",
        "x",
        f"x\n{{off}}{P}\n{{0}}{{on}}{P}",
        (True, 0, P),
    ),
    (
        "status unknown",
        "x",
        f"x\n{{off}}\x1b]133;D;0\x07{P}\n{{?}}{{on}}{P}",
        (True, None, P),
    ),
    ("cd", "cd /x", "cd /x\n{off}{0}{on}me@host:/x$ ", (True, 0, "")),
    # It asks, or runs on: no mark, so nothing has ended.
    ("read -e asks", "read -e x", "read -e x\n{off}{on}" + P, (False, None, None)),
    ("unfinished loop", "for i in 1", "for i in 1\n{off}{on}> ", (False, None, None)),
    ("still running", "sleep 9 $(x)", "sleep 9 $(x)\n{off}", (False, None, None)),
    # Several lines.
    (
        "block, a mark a line",
        "ls\n# all\nfalse",
        "ls\n{off}a\n{0}{on}$ # all\n{off}{0}{on}$ false\n{off}{1}{on}" + P,
        (True, 1, "a"),
    ),
    ("block, old bash", "a\nb", f"a\n1\n{{0}}{P}b\n2\n{{0}}{P}", (True, 0, f"1\n{P}b\n2")),
    ("block, mid way", "a\nb $(c)", "a\n{off}1\n{0}{on}$ b\n{off}2\n", (False, None, None)),
    (
        "loop over lines",
        LOOP3,
        "for\n{off}{on}> do\n{off}{on}> done\n{off}1\n2\n{0}{on}" + P,
        (True, 0, "1\n2"),
    ),
    # The limit: an old Bash has no paste marks to say that it reads a new line.
    (
        "loop over lines, old bash",
        LOOP3,
        "for\n> do\n> done\n1\n2\n{0}" + P,
        (False, None, None),
    ),
    (
        "block ends in read -e",
        "a\nread -e x",
        "a\n{off}1\n{0}{on}$ read\n{off}{on}",
        (False, None, None),
    ),
    (
        "block ends in read -e, old",
        "a\nread -e x",
        f"a\n1\n{{0}}{P}read -e x\n",
        (False, None, None),
    ),
    # The shell's editor did not take every line, so more of the block may still run.
    ("read takes the next line", "read x\nls", "read x\n{off}{0}{on}" + P, (False, None, None)),
    ("block, next line not taken yet", "a\nb $(c)", "a\n{off}1\n{0}{on}" + P, (False, None, None)),
    (
        "here-document",
        "cat <<E\nhi\nE",
        "cat\n{off}{on}> hi\n{off}{on}> E\n{off}hi\n{0}{on}" + P,
        (True, 0, "hi"),
    ),
    # It may leave work behind: our mark decides nothing, and the prompt rule stays silent.
    ("cmd &", "sleep 9 &", "sleep 9 &\n{off}[1] 7\n{0}{on}" + P, (False, None, None)),
    ("(cmd &)", "(sleep 9 &)", "(sleep 9 &)\n{off}{0}{on}" + P, (False, None, None)),
    ("cmd & wait", "sleep 1 & wait", "x\n{off}[1] 7\n{0}{on}" + P, (False, None, None)),
    ("a | b &", "a | b &", "a | b &\n{off}[1] 7\n{0}{on}" + P, (False, None, None)),
    (
        "one & in a block",
        "a\ns &\nb",
        "a\n{off}{0}{on}$ s\n{off}{0}{on}$ b\n{off}{0}{on}" + P,
        (False, None, None),
    ),
    ("> >()", "make > >(tee l)", "make\n{off}a\n{2}{on}" + P, (False, None, None)),
    ("<() in a pipe", "cat <(x) | cat", "cat\n{off}a\n{2}{on}" + P, (False, None, None)),
    ("| tee >()", "make | tee >(cat)", "make\n{off}a\n{2}{on}" + P, (False, None, None)),
    # The search reads no quotes: a plain command then ends as with no mark.
    ("& in quotes", "curl 'x?a=1&b=2'", "x\n{off}a\n{0}{on}" + P, (True, None, "a")),
    ("&& and 2>&1", "a && b 2>&1 | c &> l", "x\n{off}a\n{4}{on}" + P, (True, 4, "a")),
    # Bash takes a line at CR and at LF: the first command's mark is not the block's.
    (
        "CRLF block, mid way",
        "a\r\nb $(c)",
        "a\n{off}1\n{0}{on}$ \n{off}{0}{on}$ b\n{off}",
        (False, None, None),
    ),
    # No mark of ours, the hook was lost: today's rule, by the prompt.
    ("lost hook, plain", "ls", "ls\n{off}a\n{on}" + P, (True, None, "a")),
    (
        "lost hook, loop",
        "for i in 1; do ls; done",
        "x\n{off}a\n{on}" + P,
        (False, None, None),
    ),
    (
        "hook lost mid block",
        "a\nb",
        "a\n{off}1\n{0}{on}$ b\n{off}2\n{on}" + P,
        (True, None, "1\n2"),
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
    ended, code, text = want
    assert (out.done, out.exit_code) == (ended, code)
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
    assert sess.scrollback.endswith(b"$ ab") and sess.run_end[:2] == (sess.output_bytes - 1, 7)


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
async def test_a_flood_after_the_run_does_not_push_its_output_out(instant, monkeypatch):
    sess = await _tab("ls\n")
    await terminal._record_and_forward_terminal_output(sess, _shown("ls\n{off}a\n{0}{on}" + P))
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
@pytest.mark.parametrize("before", ["", "x" * 60_000 + "\n"], ids=["short", "long"])
async def test_a_prompt_hook_that_floods_the_tab_costs_no_output(instant, monkeypatch, before):
    """The scrollback lets go of the result before it is read. What was kept of it is
    bounded, and let go once the run is read."""
    limit = terminal._SCROLLBACK_MAX
    sess = await _tab("ls\n")
    await terminal._record_and_forward_terminal_output(sess, _shown("ls\n{off}" + before))
    flood = "y" * (limit + 1)
    await terminal._record_and_forward_terminal_output(sess, _shown("RESULT\n{3}" + flood))
    await terminal._record_and_forward_terminal_output(sess, _shown("{on}" + P))
    assert b"RESULT" not in sess.scrollback and len(sess.run_end[2]) <= limit + 4096
    out = await _run(sess, "ls", monkeypatch)
    assert (out.done, out.exit_code, out.text.splitlines()[-1]) == (True, 3, "RESULT")
    assert "y" not in out.text and sess.run_end is None
    # Nor is one kept for a later line, which nobody reads.
    await terminal._record_and_forward_terminal_output(sess, _shown("{0}"))
    assert sess.run_end is None


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STOPS)
@pytest.mark.parametrize("command", ["vi $(x)", "make", "make 'a&b'"])
async def test_a_stopped_command_has_not_ended(instant, monkeypatch, name, command):
    """Stopped from elsewhere: no Ctrl-Z was typed, and the prompt is back."""
    monkeypatch.setattr(terminal, "run_editor_open", bool)
    sess = await _tab(command + "\n")
    mark = "{%d}" % (128 + getattr(signal, name))
    shown = f"{command}\n{{off}}a\n[1]+  Stopped  {command}\n{mark}{{on}}{P}"
    await terminal._record_and_forward_terminal_output(sess, _shown(shown))
    assert (await _run(sess, command, monkeypatch)).done is False


@pytest.mark.asyncio
@pytest.mark.parametrize("typed_after,done", [(False, False), (True, True)])
@pytest.mark.skipif(not hasattr(signal, "SIGSTOP"), reason="no SIGSTOP")
async def test_a_stop_after_an_answer(instant, monkeypatch, typed_after, done):
    """An answer ends the count of a block's marks, not what the stop says. A run that
    was over by then stays so."""
    monkeypatch.setattr(terminal, "run_editor_open", bool)
    command = "pwd\nsh ask"
    sess = await _tab(command + "\n")
    end = "{0}{on}" + P if typed_after else ""
    first = _shown("pwd\n{off}/x\n{0}{on}$ sh ask\n{off}Name?" + end)
    await terminal._record_and_forward_terminal_output(sess, first)
    await _send(sess, "me\n")
    stop = _shown("me\n{off}[1]+  Stopped  sh ask\n{%d}{on}" % (128 + signal.SIGSTOP) + P)
    await terminal._record_and_forward_terminal_output(sess, stop)
    assert (await _run(sess, command, monkeypatch)).done is done


@pytest.mark.asyncio
@pytest.mark.parametrize("marks,done", [("{0}", False), ("{0}{on}", True)])
async def test_later_commands_never_finish_an_older_run(instant, monkeypatch, marks, done):
    """A loop over lines whose end an old Bash cannot show: the user goes on in the tab."""
    monkeypatch.setattr(terminal, "run_editor_open", bool)
    sess = await _tab(LOOP3 + "\n")
    await terminal._record_and_forward_terminal_output(
        sess, _shown("x\n{off}{on}> \n{off}{on}> \n{off}1\n" + marks + P)
    )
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


# -- this host's real Bash ------------------------------------------------------------

BASH = shutil.which("bash")
real_bash = pytest.mark.skipif(
    terminal.platform_compat.IS_WINDOWS or not BASH, reason="needs a POSIX Bash"
)
#: The login Bash reads this host's ``/etc/profile`` before the test's own profile. This
#: drops the array elements the host appended to ``PROMPT_COMMAND``, and ``PS0``; element
#: zero, the line the tab inherited, stays. It assumes the host only appends: systemd's
#: ``/etc/profile.d/80-systemd-osc-context.sh`` (Ubuntu 26.04) appends a function of its
#: own, which runs ``$(...)``, fires the user's traps and prints OSC 3008 to the shell's
#: output, and sets ``PS0``.
HOST_PROMPT_OFF = (
    "_kc_host=${PROMPT_COMMAND-}; unset PROMPT_COMMAND PS0\n"
    "PROMPT_COMMAND=$_kc_host; export PROMPT_COMMAND; unset _kc_host\n"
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
        (tmp_path / ".bash_profile").write_text(f"{HOST_PROMPT_OFF}PS1='P$ '\n{profile}\n")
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
    ],
)
async def test_real_bash_marks_the_end_with_its_status(real_tab, command, code, text):
    async with real_tab() as tab:
        out = await tab.run(command)
        assert (out.done, out.exit_code) == (True, code)
        if text is not None:
            # A Bash with no paste marks can leave a second echo of the command in front.
            assert set(text.splitlines()) <= set(out.text.splitlines())
        # The id is in no byte a client or a chat gets.
        assert tab.sess.end_mark_id and tab.sess.end_mark_id.encode() not in tab.seen
        assert len(tab.sess.end_mark_id) == 32 and b"KiroCrewEnd" not in tab.seen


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
        'echo "ENV=$(env | grep -cE "^(BASH_FUNC_)?_(kirocrew|KIROCREW_PROMPT)")"\n'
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
    "wrap,code",
    [
        # starship 1.27: it keeps the status, then runs ours after a `[[`.
        (
            'starship_precmd() { STARSHIP_CMD_STATUS=$?; if [[ -n x ]]; then eval "$OURS"; fi; }\n'
            "PROMPT_COMMAND=starship_precmd",
            1,
        ),
        ("PROMPT_COMMAND='__bp_last_ret_value=$?; :'$'\\n'\"$OURS\"", 1),
        ("PROMPT_COMMAND=': ;'\"$OURS\"", None),
        ('tool() { :; eval "$OURS"; }\nPROMPT_COMMAND=tool', None),
    ],
    ids=["starship", "bash-preexec", "a hook before ours", "another wrapper"],
)
async def test_a_tool_that_wraps_the_prompt_line_never_makes_a_failure_a_success(
    real_tab, wrap, code
):
    async with real_tab('OURS="$PROMPT_COMMAND"\n' + wrap) as tab:
        out = await tab.run("false")
        assert (out.done, out.exit_code) == (True, code)


@real_bash
@pytest.mark.asyncio
async def test_a_function_that_runs_the_prompt_command_ends_nothing(real_tab):
    async with real_tab('cd() { builtin cd "$@" && eval "$PROMPT_COMMAND"; }') as tab:
        out = await tab.run("cd / && sleep 0.7 && echo late && (exit 3)")
        assert (out.done, out.exit_code) == (True, 3) and out.text.endswith("late")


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
        ("set -e; PATH=/nowhere", "echo hi", 0),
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
async def test_without_a_random_source_there_are_no_marks(real_tab, monkeypatch):
    setup = terminal._PROMPT_SETUP.replace("/dev/urandom", "/dev/no-such-file")
    monkeypatch.setattr(terminal, "_PROMPT_SETUP", setup)
    async with real_tab() as tab:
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
@pytest.mark.parametrize(
    "profile,command",
    [
        ("", "sleep 30 &"),
        ("", "echo a\nsleep 30 | cat &\necho b"),
        ("later() { sleep 30 & }", "for i in 1; do later; done"),
        ("", "for i in 1; do echo x > >(cat); done"),
        ("exec > >(cat)", "for i in 1; do echo x; done"),
        ("exec 2> >(cat)", "for i in 1; do echo x >&2; done"),
    ],
    ids=[
        "job",
        "pipeline in a block",
        "job in a function",
        "reader",
        "shell through a reader",
        "errors through a reader",
    ],
)
async def test_no_mark_once_work_may_be_left_behind(real_tab, monkeypatch, profile, command):
    """Seen where the marks are taken out: the text of some of these stops the count, too."""
    take, seen = terminal._take_end_marks, []

    def note(sess, data):
        data, marks = take(sess, data)
        seen.extend(marks if sess.run_output_from is not None else [])
        return data, marks

    monkeypatch.setattr(terminal, "_take_end_marks", note)
    async with real_tab(profile) as tab:
        sess = tab.sess
        await tab.ws.send_bytes(command.encode() + b"\n")
        await async_wait_until(lambda: sess.run_output_from is not None)
        await tab.ws.send_bytes(b"echo OV''ER\n")
        await async_wait_until(lambda: b"OVER" in tab.seen)
        assert len(seen) == command.startswith("echo a")


@real_bash
@pytest.mark.asyncio
async def test_a_profiles_array_hook_still_runs(real_tab):
    """Before Bash 5.1 only element zero runs, so our line gives way and marks nothing."""
    async with real_tab("PROMPT_COMMAND+=('echo SAW=$?')") as tab:
        out = await tab.run("false")
        assert out.done and out.exit_code in (1, None)
        await async_wait_until(lambda: b"SAW=1" in tab.seen)


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["profile", "array", "typed", "nested"])
@pytest.mark.parametrize("sep", [" && ", "&&", "  \t&& "])
async def test_a_command_chained_behind_our_line_runs_after_a_failure(real_tab, sep, where):
    """There our line leaves 0, or the failed command's status would skip it."""
    chained = f"PROMPT_COMMAND=\"${{PROMPT_COMMAND:+$PROMPT_COMMAND{sep}}}echo SAW''IT\""
    profile = {"typed": "", "array": chained + "; PROMPT_COMMAND+=(:)"}.get(where, chained)
    async with real_tab(profile) as tab:
        if where == "typed":
            await tab.ws.send_bytes(chained.encode() + b"\n")
        elif where == "nested":
            await tab.ws.send_bytes(b"bash --norc\n")
        for n in range(2, 5):
            await async_wait_until(lambda n=n: tab.seen.count(b"SAWIT") >= n - 1)
            await tab.ws.send_bytes(b"false\n")


@real_bash
@pytest.mark.asyncio
async def test_a_run_ends_as_with_no_mark_where_a_command_is_chained(real_tab):
    async with real_tab('PROMPT_COMMAND="$PROMPT_COMMAND && :"') as tab:
        out = await tab.run("echo a")
        assert (out.done, out.exit_code, tab.sess.run_marks) == (True, None, 0)


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["", "od >/dev/null 2>&1"], ids=["", "in the shell's table"])
async def test_no_program_of_the_users_path_runs_when_the_tab_opens(real_tab, tmp_path, profile):
    """A project's own ``od`` may be first on ``PATH``. Every name there is a trap."""
    bin_dir, ran = tmp_path / "bin", tmp_path / "ran"
    bin_dir.mkdir()
    for name in ("od", "command", "builtin", "printf", "case", "exit"):
        fake = bin_dir / name
        fake.write_text(f"#!/bin/sh\necho {name} >> '{ran}'\n")
        fake.chmod(0o755)
    async with real_tab(f"PATH='{bin_dir}':$PATH\n{profile}\n: > '{ran}'") as tab:
        assert (ran.read_text(), len(tab.sess.end_mark_id)) == ("", 32)
        out = await tab.run("for i in 1; do echo $i; done; (exit 4)")
        assert (out.done, out.exit_code, ran.read_text()) == (True, 4, "")


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first,second",
    [
        ("echo a", "sleep 2; echo b; (exit 5)"),
        ("printf '\\033[?2004h\\033[?2004l'", "sleep 2; echo b; (exit 5)"),
        ("echo a", "sh -c 'sleep 2; exit 5'"),
    ],
    ids=["", "a program's paste marks", "plain, so the prompt checks look too"],
)
async def test_a_slow_browser_does_not_end_a_block_half_way(real_tab, monkeypatch, first, second):
    """The PTY is read no further while a send waits, so what is known is old: the first
    line has ended and the prompt is back. A program like vim writes paste marks, too."""
    async with real_tab() as tab:
        sess, held = tab.sess, threading.Event()
        await async_wait_until(lambda: b"P$ " in tab.seen)
        if PASTE_ON not in tab.seen:
            pytest.skip("no paste marks before Bash 5.1, and no such rule")
        send, write = web.WebSocketResponse.send_bytes, terminal._write_all

        async def slow(ws, data, *args, **kw):
            if sess.run_marks == 1 and sess.run_editor_reading and not held.is_set():
                held.set()
                await asyncio.sleep(3 * tro._QUIET_SECONDS)
            await send(ws, data, *args, **kw)

        def second_line_after_the_prompt(fd, data):
            one, rest = data.split(b"\n", 1)
            write(fd, one + b"\n")
            assert not rest or held.wait(10)
            write(fd, rest)

        monkeypatch.setattr(web.WebSocketResponse, "send_bytes", slow)
        monkeypatch.setattr(terminal, "_write_all", second_line_after_the_prompt)
        await tab.ws.send_bytes(f"{first}\n{second}\n".encode())
        await async_wait_until(lambda: sess.run_output_from is not None)
        out = await finished(
            tro.collect(sess, command=f"{first}\n{second}", still_running=lambda _: True),
            "the block",
        )
        assert (out.done, out.exit_code, sess.run_marks) == (True, 5, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("busy,done", [(True, False), (False, True)])
async def test_a_key_typed_while_the_browser_is_slow_ends_nothing(instant, monkeypatch, busy, done):
    """The prompt known then is the one after the first line; the second asks by now."""
    monkeypatch.setattr(terminal, "line_editor_reading", lambda _: True)
    sess = await _tab("echo early\nask\n")
    first = _shown("echo early\n{off}early\n{0}{on}" + P)
    await terminal._record_and_forward_terminal_output(sess, first)
    sess.output_busy = busy
    await _send(sess, "x")
    sess.output_busy = False
    if busy:
        await terminal._record_and_forward_terminal_output(sess, _shown("ask\n{off}{on}Name: x"))
    assert (await _run(sess, "echo early\nask", monkeypatch)).done is done


@pytest.mark.asyncio
async def test_an_answer_sent_while_the_browser_is_slow_ends_nothing(instant, monkeypatch):
    monkeypatch.setattr(terminal, "line_editor_reading", lambda _: True)
    sess = await _tab("echo early\nask\n")
    first = _shown("echo early\n{off}early\n{0}{on}" + P)
    await terminal._record_and_forward_terminal_output(sess, first)
    sess.output_busy = True
    await _send(sess, "me\n")
    out = await tro.collect(sess, command="echo early\nask", wait=0, still_running=lambda _: True)
    assert out and not out.done


@pytest.mark.asyncio
@pytest.mark.parametrize("still_busy", [False, True], ids=["read again", "wedged"])
@pytest.mark.parametrize(
    "shell,command",
    [("/bin/zsh", "ls"), ("/bin/bash", "ls"), ("/bin/bash", "ls 'a&b'\nls")],
    ids=["zsh", "hook lost", "mark not used"],
)
async def test_a_slow_browser_changes_nothing_where_the_prompt_decides(
    instant, monkeypatch, shell, command, still_busy
):
    """No mark of ours decides, so the run ends once its prompt is back, whatever the
    reader was doing when a key was typed or is doing now."""
    monkeypatch.setattr(terminal, "line_editor_reading", lambda s: s.scrollback.endswith(b"$ "))
    sess = await _tab(command + "\n")
    sess.shell = shell
    await terminal._record_and_forward_terminal_output(sess, _shown("ls\n{off}a\n"))
    sess.output_busy = True
    await _send(sess, "\x03")
    mark = "{0}" if "&" in command else ""
    await terminal._record_and_forward_terminal_output(sess, _shown("^C\n" + mark + "{on}" + P))
    sess.output_busy = still_busy
    out = await tro.collect(sess, command=command, wait=0, still_running=lambda _: True)
    assert out and out.done


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize("command", [LOOP3, "cat <<E\n1\n2\nE", "f() {\necho 1\necho 2\n}; f"])
async def test_a_command_over_lines_ends_where_bash_says_its_lines_were_taken(real_tab, command):
    async with real_tab() as tab:
        await tab.ws.send_bytes(command.encode() + b"\n")
        await async_wait_until(lambda: tab.sess.run_end is not None)
        # Bash before 5.1 writes no paste marks, and the run ends by nothing.
        if tab.sess.run_output_accepted:
            out = await tro.collect(tab.sess, command=command, still_running=lambda _: True)
            assert out and (out.done, out.exit_code) == (True, 0)
            assert out.text.splitlines()[-2:] == ["1", "2"]


@real_bash
@pytest.mark.asyncio
async def test_a_command_stopped_from_elsewhere_has_not_ended(real_tab):
    async with real_tab() as tab:
        sess = tab.sess
        await tab.ws.send_bytes(b"sh -c 'kill -STOP $$; echo LA''TER'\n")
        await async_wait_until(lambda: sess.run_suspended)
        assert (sess.run_end, sess.run_lines, b"LATER" in tab.seen) == (None, 0, False)
        await tab.ws.send_bytes(b"kill -KILL %1\n")


@real_bash
@pytest.mark.asyncio
async def test_our_line_starts_no_process_and_calls_no_function_of_the_users(real_tab):
    profile = """PROMPT_COMMAND+='; echo SAW''IT=$?'
exit() { echo LOG''OUT; }; trap 'echo CHI''LD' CHLD; set -m"""
    async with real_tab(profile) as tab:
        await async_wait_until(lambda: b"SAWIT=0" in tab.seen)
        before = tab.seen.count(b"CHILD")
        await tab.ws.send_bytes(b"false\n")
        await async_wait_until(lambda: b"SAWIT=1" in tab.seen)
        assert (tab.seen.count(b"CHILD"), b"LOGOUT" in tab.seen) == (before, False)


@real_bash
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "inherited,profile",
    [
        ("echo INHER''ITED", "PROMPT_COMMAND+=(:)"),
        ("", "PROMPT_COMMAND+=\" && echo INHER''ITED\"; PROMPT_COMMAND+=(:)"),
    ],
    ids=["inherited", "appended text"],
)
async def test_an_array_hook_leaves_the_text_behind_our_line_running(
    real_tab, monkeypatch, inherited, profile
):
    monkeypatch.setenv("PROMPT_COMMAND", inherited)
    async with real_tab(profile) as tab:
        for n in range(1, 4):
            await async_wait_until(lambda n=n: tab.seen.count(b"INHERITED") >= n)
            await tab.ws.send_bytes(b":\n")
        assert b"syntax error" not in tab.seen


@real_bash
@pytest.mark.asyncio
async def test_a_lost_hook_falls_back_to_the_prompt(real_tab):
    """The run takes the hook away itself: the plain rule ends it, with no exit code."""
    async with real_tab("drop() { PROMPT_COMMAND=:; echo dropped; }") as tab:
        out = await tab.run("drop")
        assert (out.done, out.exit_code, out.text.splitlines()[-1]) == (True, None, "dropped")
