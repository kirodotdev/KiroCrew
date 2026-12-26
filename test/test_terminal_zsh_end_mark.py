"""How a Run in terminal tab's own zsh marks the start and the end of each command.

The state table below is zsh's in ``crew-mode.md`` ("When a run has ended"). It feeds the
marks through the real transport with a scripted terminal. This host's real zsh is driven in
``test_terminal_zsh_real_shell.py``; what Bash and zsh share is tested in
``test_terminal_bash_end_mark.py``.
"""

from __future__ import annotations

import configparser
import os
import sys
from pathlib import Path

import pytest
from terminal_end_mark_helpers import ID, _instant, _mark, _run, _send, _shown, _tab

from conftest import assert_rejected_without_backtracking
from kiro_crew.dashboard import terminal_run_output as tro
from kiro_crew.dashboard.handlers import terminal
from kiro_crew.dashboard.handlers.terminal_session import _TerminalSession

ZSH = "/bin/zsh"
P = "me@host ~ % "
NEXT = P + "{on}"
LOOP3 = "for i in 1 2\ndo echo $i\ndone"
#: What zsh prints at every prompt, before any hook, so the prompt starts on a new line.
SP = b"\x1b[1m\x1b[7m%\x1b[27m\x1b[1m\x1b[0m" + b" " * 79 + b"\r \r"
NO = (False, None, None)


@pytest.fixture
def instant(monkeypatch):
    _instant(monkeypatch)


def _start(id_: str = ID) -> bytes:
    return b"\x1b]133;C;aid=%s\x07" % id_.encode()


def _zsh(script: str) -> bytes:
    """*script* as zsh writes it: ``{C}`` our start mark, ``{0}`` the prompt's fill and our
    end mark with that status, ``{bare}`` the mark alone, ``{on}``/``{off}`` the line editor's
    paste marks."""
    out = b""
    for i, piece in enumerate(script.replace("}", "{").split("{")):
        if i % 2 == 0:
            out += piece.replace("\n", "\r\n").encode()
        elif piece in ("on", "off"):
            out += _shown("{%s}" % piece)
        elif piece == "bare":
            out += _mark(0)
        else:
            out += _start() if piece == "C" else SP + _mark(int(piece))
    return out


#: (kind, command, what zsh writes after it) -> (ended, exit code, output)
TABLE = [
    # One line: its mark ends it.
    ("plain", "ls", "ls{off}\n{C}a\n{0}" + NEXT, (True, 0, "a")),
    ("fails", "false", "false{off}\n{C}{1}" + NEXT, (True, 1, "")),
    ("no newline at the end", "printf abc", "x{off}\n{C}abc{0}" + NEXT, (True, 0, "abc")),
    ("loop", "for i in 1; do echo $i; done", "x{off}\n{C}1\n{3}" + NEXT, (True, 3, "1")),
    ("$(...)", "echo $(date)", "x{off}\n{C}now\n{0}" + NEXT, (True, 0, "now")),
    ("no prompt after it yet", "ls", "ls{off}\n{C}a\n{0}", (True, 0, "a")),
    ("a later hook's output", "ls", "ls{off}\n{C}a\n{0}HOOK\n" + NEXT, (True, 0, "a")),
    # zsh refuses the line before it runs: no start mark, and the error is the output.
    (
        "syntax error",
        "echo )",
        "echo ){off}\nzsh: parse error near `)'\n{1}" + NEXT,
        (True, 1, "zsh: parse error near `)'"),
    ),
    # Several lines: over once each has its mark, each command's output and no prompt.
    (
        "block",
        "ls\n\nfalse",
        f"ls{{off}}\n{{C}}a\n{{0}}{NEXT}{{off}}\n{{0}}{NEXT}false{{off}}\n{{C}}b\n{{1}}{NEXT}",
        (True, 1, "a\nb"),
    ),
    (
        "block, a line's output has no newline",
        "printf a\nls",
        f"p{{off}}\n{{C}}a{{0}}{NEXT}ls{{off}}\n{{C}}b\n{{0}}{NEXT}",
        (True, 0, "a\nb"),
    ),
    # One command over several lines has one mark: the editor took them all and reads again.
    (
        "loop over lines",
        LOOP3,
        "for{off}\nfor> {on}do{off}\nfor> {on}done{off}\n{C}1\n2\n{0}" + NEXT,
        (True, 0, "1\n2"),
    ),
    ("block, mid way", "a\nb $(c)", f"a{{off}}\n{{C}}1\n{{0}}{NEXT}b{{off}}\n{{C}}2\n", NO),
    ("block, next line not taken yet", "a\nb $(c)", "a{off}\n{C}1\n{0}" + NEXT, NO),
    # `!!` brings back a loop of three lines for one typed: it is one mark all the same.
    (
        "history brings back more lines",
        LOOP3 + "\n!!\nsleep 9 $(x)",
        "f{off}\nfor> {on}d{off}\nfor> {on}d{off}\n{C}1\n{0}"
        + f"{NEXT}!!{{off}}\n{{C}}1\n{{0}}{NEXT}s{{off}}\n{{C}}",
        NO,
    ),
    (
        "a recording with the editor's own marks",
        "cat rec\nsleep 9 $(x)\nls",
        f"cat{{off}}\n{{C}}{{on}}x{{off}}{{on}}y{{off}}\n{{0}}{NEXT}s{{off}}\n{{C}}",
        NO,
    ),
    (
        "syntax error inside a block",
        "for i in 1\ndo )\ndone\nls",
        "f{off}\nfor> {on}do ){off}\nerr\n{1}"
        + f"{NEXT}done{{off}}\nerr\n{{1}}{NEXT}ls{{off}}\n{{C}}a\n{{0}}{NEXT}",
        (True, 0, "err\nerr\na"),
    ),
    # It asks, or runs on.
    ("unfinished", "for i in 1", "for{off}\nfor> {on}", NO),
    ("asks", "read x", "read x{off}\n{C}", NO),
    ("vared asks", "vared x", "vared x{off}\n{C}{on}1", NO),
    ("read takes the next line", "read x\nls $(x)", "read x{off}\n{C}ls\n{0}" + NEXT, NO),
    # It may leave work behind: no mark is counted.
    ("cmd &", "sleep 9 &", "s{off}\n{C}[1] 7\n{0}" + NEXT, NO),
    ("cmd &!", "sleep 9 &!", "s{off}\n{C}{0}" + NEXT, NO),
    ("> >()", "make > >(tee l)", "m{off}\n{C}a\n{2}" + NEXT, NO),
    # A terminal device in the text: zsh may copy the output to it behind the prompt's back.
    (">file >/dev/tty", "seq 9 >l >/dev/tty; :", "m{off}\n{C}a\n{0}" + NEXT, (True, None, "a")),
    ("loop to stderr's file", "for i in 1; do a >/dev/stderr; done", "m{off}\n{C}{0}" + NEXT, NO),
    (
        ">file 2>&1, and >&2",
        "for i in 1; do a >x 2>&1 || b >&2; done",
        "m{off}\n{C}{2}" + NEXT,
        (True, 2, ""),
    ),
    (
        "2>/dev/null",
        "for i in 1; do a 2>/dev/null; done",
        "m{off}\n{C}a\n{0}" + NEXT,
        (True, 0, "a"),
    ),
    # Its output cannot be told from the rest (no paste marks, no fill of zsh's own).
    ("paste marks off", "ls", "ls\n{C}a\n{3}" + P, NO),
    ("paste marks off, loop", LOOP3, "for\ndo\ndone\n{C}1\n2\n{0}" + P, NO),
    ("paste marks off, refused", "echo )", "echo )\nerr\n{1}" + P, NO),
    ("no fill", "for i in 1; do ls; done", "x{off}\n{C}a\n{bare}" + NEXT, NO),
    # No mark: today's rule, by the prompt.
    ("hook lost, plain", "ls", "ls{off}\na\n" + NEXT, (True, None, "a")),
    ("hook lost, loop", "for i in 1; do ls; done", "x{off}\na\n" + NEXT, NO),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command,shown,want", [row[1:] for row in TABLE], ids=[r[0] for r in TABLE]
)
async def test_when_a_run_has_ended(instant, monkeypatch, command, shown, want):
    sess = await _tab(command + "\n", ZSH, P)
    data = _zsh(shown)
    for at in range(0, len(data), 7):
        await terminal._record_and_forward_terminal_output(sess, data[at : at + 7])
    monkeypatch.setattr(tro, "_run_editor_open", lambda s: s.scrollback.endswith(b"% \x1b[?2004h"))
    out = await tro.collect(sess, command=command, wait=0, still_running=lambda _: True)
    ended, code, text = want
    assert out and (out.done, out.exit_code) == (ended, code)
    if text is not None:
        assert (out.text, out.cut) == (text, False)
    assert ID.encode() not in sess.scrollback and b"133;" not in sess.scrollback


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shown,text",
    [
        # What looks like the fill in the output is the command's own.
        (SP + b"all\r\n" + SP + _mark(0), None),
        # Paste marks in the output are the command's, not the line editor's.
        (b"\x1b[?2004hONE\x1b[?2004lTWO\r\n" + SP + _mark(0), "ONETWO"),
        # What a `precmd` function prints comes behind the fill.
        (b"a\r\n" + SP + b"HOOK\r\n" + _mark(0), "a"),
    ],
    ids=["a fill of its own", "paste marks", "precmd function"],
)
async def test_the_output_is_exact(instant, monkeypatch, shown, text):
    sess = await _tab("x $(y)\n", ZSH, P)
    shown = _zsh("x{off}\n{C}") + shown + _zsh(NEXT)
    await terminal._record_and_forward_terminal_output(sess, shown)
    out = await _run(sess, "x $(y)", monkeypatch)
    assert out.done
    assert out.text == text if text is not None else out.text.endswith("all")


@pytest.mark.asyncio
@pytest.mark.parametrize("mark", [_start(), _mark(130)], ids=["start", "end"])
async def test_a_mark_split_over_two_reads_is_still_taken_out(mark):
    for cut in range(1, len(mark)):
        sess = await _tab("ls\n", ZSH, P)
        for part in (b"a" + mark[:cut], mark[cut:] + b"b"):
            await terminal._record_and_forward_terminal_output(sess, part)
        assert sess.scrollback.endswith(b"% ab")


@pytest.mark.asyncio
async def test_a_hook_that_floods_the_tab_costs_no_output(instant, monkeypatch):
    """Between two lines and after the last, the scrollback lets go of the results."""
    sess = await _tab("a\nb\n", ZSH, P)
    flood = "y" * (terminal._SCROLLBACK_MAX + 1)
    for part in ("a{off}\n{C}ONE\n{0}" + flood, NEXT + "b{off}\n{C}TWO\n{4}" + flood, NEXT):
        await terminal._record_and_forward_terminal_output(sess, _zsh(part))
    assert len(sess.run_end[2]) < 100
    out = await _run(sess, "a\nb", monkeypatch)
    assert (out.done, out.exit_code, out.text, out.cut) == (True, 4, "ONE\nTWO", False)
    assert sess.run_end is None


@pytest.mark.parametrize("code", [b"\x0f", b"\x1b[m", b"\x1b[1m%\x1b[1m", b" "])
def test_a_long_run_of_colour_codes_is_read_once(code):
    """It runs on the event loop."""

    def reject(text):
        sess = _TerminalSession("t", 7, scrollback=bytearray(text), run_output_accepted=True)
        sess.run_said_from = 0
        assert terminal._zsh_output(sess, len(text), b"") is None

    assert_rejected_without_backtracking(reject, lambda n: b"\x1b[7m%\x1b[0m" + code * n + b"x")


@pytest.mark.asyncio
async def test_what_is_kept_of_many_lines_is_bounded_and_says_it_was_cut(instant, monkeypatch):
    command = "a\n" * 9
    sess = await _tab(command, ZSH, P)
    for _ in range(9):
        shown = "a{off}\n{C}" + "x" * 20_000 + "\n{0}" + NEXT
        await terminal._record_and_forward_terminal_output(sess, _zsh(shown))
        assert len(sess.run_end[2]) <= terminal._SCROLLBACK_MAX + 4096
    out = await _run(sess, command, monkeypatch)
    assert out.done and out.cut


@pytest.mark.asyncio
async def test_a_long_output_says_it_was_cut(instant, monkeypatch):
    """The scrollback let go of the command's first lines, and of its start mark's place."""
    sess = await _tab("seq 9\n", ZSH, P)
    await terminal._record_and_forward_terminal_output(sess, _zsh("seq{off}\n{C}FIRST\n"))
    for _ in range(9):
        await terminal._record_and_forward_terminal_output(sess, b"1\r\n" * 4000)
    await terminal._record_and_forward_terminal_output(sess, _zsh("{0}" + NEXT))
    out = await _run(sess, "seq 9", monkeypatch)
    assert out.done and out.cut and "FIRST" not in out.text and out.text.endswith("1\n1")


@pytest.mark.asyncio
async def test_a_tab_says_its_id_once(instant):
    """zsh says it before any file of the user's runs, and has no readiness step: the first
    one counts, whatever was typed already. A second one is another's: no mark is trusted."""
    said = b"\x1b]697;KiroCrewEnd;t0k;%s\x07"
    sess = await _tab("ls\n", ZSH, P)
    sess.end_mark_id, sess.end_mark_said = "", False
    await terminal._record_and_forward_terminal_output(sess, said % ID.encode())
    assert sess.end_mark_id == ID and b"KiroCrewEnd" not in sess.scrollback
    await terminal._record_and_forward_terminal_output(sess, _zsh("ls{off}\n{C}a\n{0}"))
    assert sess.run_end is not None
    theirs = "b" * 32
    for _ in range(2):
        await terminal._record_and_forward_terminal_output(sess, said % theirs.encode())
        assert (sess.end_mark_id, sess.run_end) == ("", None)
    marks = _start(theirs) + _mark(0, id_=theirs)
    await terminal._record_and_forward_terminal_output(sess, marks)
    assert sess.run_end is None and b"133;" not in sess.scrollback


@pytest.mark.asyncio
async def test_what_is_typed_later_is_not_the_runs(instant, monkeypatch):
    sess = await _tab("ls\n", ZSH, P)
    await terminal._record_and_forward_terminal_output(sess, _zsh("ls{off}\n{C}a\n{0}" + NEXT))
    await _send(sess, "secret\n")
    later = _zsh("secret{off}\n{C}b\n{127}" + NEXT)
    await terminal._record_and_forward_terminal_output(sess, later)
    out = await _run(sess, "ls", monkeypatch)
    assert (out.done, out.interrupted, out.exit_code, out.text) == (True, False, 0, "a")


@pytest.mark.asyncio
async def test_a_bash_tab_knows_nothing_of_zshs_marks(instant):
    """The shared code changes nothing for Bash: what only zsh writes is any other output."""
    sess = await _tab("cat $(x)\n")
    theirs = _start() + b"ab"
    await terminal._record_and_forward_terminal_output(sess, b"cat\r\n" + theirs)
    assert sess.scrollback.endswith(theirs) and sess.run_end is None
    await terminal._record_and_forward_terminal_output(sess, SP + _mark(3))
    assert sess.run_end[1:] == (3, b"me@host:~$ cat\r\n" + theirs + SP)
    assert sess.run_marks == 1
    assert terminal.lines_to_mark(b"make >l >/dev/tty\n") == 1


# -- the start file ------------------------------------------------------------------


def test_the_start_file_is_shipped_and_nothing_else():
    """The wheel and the source archive name it; the Mac app installs that wheel."""
    folder = terminal._ZSH_START_DIR
    assert [p.name for p in folder.iterdir()] == [".zshenv"]
    root = Path(__file__).parents[1]
    rel = (folder / ".zshenv").relative_to(root / "src" / "kiro_crew").as_posix()
    cfg = configparser.ConfigParser()
    cfg.read(root / "setup.cfg", encoding="utf-8")
    assert rel in cfg["options.package_data"]["kiro_crew"].split()
    manifest = (root / "MANIFEST.in").read_text(encoding="utf-8").splitlines()
    assert f"include src/kiro_crew/{rel}" in manifest


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple's own zsh")
def test_apples_own_zsh_gets_the_start_file(monkeypatch):
    """Else the marks would be off on every Mac, and the real-zsh tests only skipped. A Mac
    has no system start file until someone makes one."""
    monkeypatch.setattr(os.path, "lexists", lambda _: False)
    assert terminal._knows_system_start("/bin/zsh")


@pytest.fixture
def program(monkeypatch, tmp_path):
    """A zsh whose system start file is *tmp_path*'s ``zshenv``, under a POSIX name."""
    exists, read = os.path.lexists, Path.read_bytes

    def at(path):
        name = Path(path).as_posix()
        return tmp_path / Path(path).name if name.startswith("/fixture/") else Path(path)

    monkeypatch.setattr(os.path, "lexists", lambda path: exists(at(path)))
    monkeypatch.setattr(Path, "read_bytes", lambda self: read(at(self)))
    built = tmp_path / "program"
    built.write_bytes(b"\x7fELF\0.zshenv\0/fixture/zshenv\0")
    return built


#: Debian's own ``/etc/zsh/zshenv``, whole.
DEBIAN = b"""\
# /etc/zsh/zshenv: system-wide .zshenv file for zsh(1).
#
# This file is sourced on all invocations of the shell.
# If the -f flag is present or if the NO_RCS option is
# set within this file, all other initialization files
# are skipped.
#
# This file should contain commands to set the command
# search path, plus other important environment variables.
# This file should not contain commands that produce
# output or assume the shell is attached to a tty.
#
# Global Order: zshenv, zprofile, zshrc, zlogin

if [[ -z "$PATH" || "$PATH" == "/bin:/usr/bin" ]]
then
\texport PATH="/usr/local/bin:/usr/bin:/bin:/usr/games"
fi
"""


@pytest.mark.parametrize(
    "text,known",
    [
        (None, True),
        (b"", True),
        (b"# comment\n\n  \t# export ZDOTDIR=/x\n", True),
        (DEBIAN, True),
        (DEBIAN + b"\n", False),
        (DEBIAN.replace(b"/usr/games", b"/opt"), False),
        (b"export ZDOTDIR=${ZDOTDIR:-~/.config/zsh}\n", False),
        (b"# comment\nexport PATH=/bin\n", False),
        (b"\0", False),
    ],
)
def test_only_known_system_start_files_are_trusted(program, tmp_path, text, known):
    if text is not None:
        (tmp_path / "zshenv").write_bytes(text)
    assert terminal._knows_system_start(str(program)) is known
    assert bool(terminal._zsh_start_env(str(program), "t0k", {})) is known
    (tmp_path / "zshenv.zwc").write_bytes(b"")
    assert not terminal._knows_system_start(str(program))


@pytest.mark.parametrize("what", ["no program", "a script", "names none", "a folder"])
def test_a_system_start_file_that_cannot_be_told_or_read_is_not_trusted(program, tmp_path, what):
    assert terminal._knows_system_start(str(program))
    if what == "no program":
        program.unlink()
    elif what == "a script":
        program.write_bytes(b"#!/bin/sh\nexec /opt/zsh\n")
    elif what == "names none":
        program.write_bytes(b"\x7fELF\0.zshenv\0")
    elif what == "a folder":
        (tmp_path / "zshenv").mkdir()
    assert not terminal._knows_system_start(str(program))


@pytest.mark.parametrize(
    "inherited,want",
    [({}, "t0k:0"), ({"ZDOTDIR": ""}, "t0k:1:"), ({"ZDOTDIR": "/a b:c"}, "t0k:1:/a b:c")],
    ids=["unset", "empty", "set"],
)
def test_the_users_zdotdir_is_handed_over(monkeypatch, inherited, want):
    monkeypatch.setattr(terminal, "_knows_system_start", lambda _: True)
    assert terminal._zsh_start_env(ZSH, "t0k", inherited) == {
        "ZDOTDIR": str(terminal._ZSH_START_DIR),
        "_KIROCREW_ZSH": want,
    }


@pytest.mark.parametrize("gone", ["folder", "file", "unreadable"])
def test_without_the_start_file_nothing_is_set(monkeypatch, tmp_path, gone):
    monkeypatch.setattr(terminal, "_knows_system_start", lambda _: True)
    folder = tmp_path / "zsh"
    if gone != "folder":
        folder.mkdir()
    if gone == "unreadable":
        (folder / ".zshenv").write_text(":", encoding="utf-8")
        monkeypatch.setattr(os, "access", lambda *_: False)
    monkeypatch.setattr(terminal, "_ZSH_START_DIR", folder)
    assert terminal._zsh_start_env(ZSH, "t0k", {"ZDOTDIR": "/z"}) == {}
