"""This host's real zsh in a dock tab: its marks, and the user's own setup beside them.

The state table is in ``test_terminal_zsh_end_mark.py``. Here each kind of command runs in a
real login zsh, through the real route, under start files that could break the marks.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import stat
import subprocess
import threading
from pathlib import Path

import pytest
from aiohttp import web
from terminal_end_mark_helpers import _real_tabs
from terminal_handler_helpers import _clear_enabled_cache  # noqa: F401 -- a fixture

from kiro_crew.dashboard import terminal_run_output as tro
from kiro_crew.dashboard.handlers import terminal
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        terminal.platform_compat.IS_WINDOWS or not shutil.which("zsh"), reason="needs zsh"
    ),
]
LOOP3 = "for i in 1 2\ndo echo $i\ndone"


@pytest.fixture
def real_tab(monkeypatch, tmp_path):
    for name in ("ZDOTDIR", "HISTFILE", "PROMPT", "PS1", "RPS1", "RPROMPT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(terminal, "_PROBE_SECONDS", 60)
    if terminal._moves_zdotdir(shutil.which("zsh"), os.environ, str(tmp_path)):
        pytest.skip("this host's own zshenv chooses ZDOTDIR")
    return _real_tabs(monkeypatch, tmp_path, "zsh", ".zshrc", "P%% ")


async def _ready(tab) -> None:
    await async_wait_until(lambda: b"P% " in tab.seen)


@pytest.mark.parametrize(
    "command,code,text",
    [
        ("for i in 1 2; do echo $i; done", 0, "1\n2"),
        ("echo $(echo hi); (exit 7)", 7, "hi"),
        ("printf abc", 0, "abc"),
        (LOOP3, 0, "1\n2"),
        ("cat <<E\na\n\nb\nE", 0, "a\n\nb"),
        ("f() {\necho in f\n}\nf\n\n(exit 5)", 5, "in f"),
        ("echo a \\\n b", 0, "a b"),
        ("echo a\n)\necho b", 0, "a\nzsh: parse error near `)'\nb"),
        (
            "ls /nope > log 2>&1; cat < log > out 2>/dev/null; echo $(( $(wc -l < out) )); (exit 4)",
            4,
            "1",
        ),
        ("x=$(ls /nope 2>&1 | wc -l) && echo $((x)) 2>&1 | cat 2>/dev/null", 0, "1"),
        ("echo x!y; false", 1, "zsh: event not found: y"),
    ],
)
async def test_the_end_is_marked_with_its_status_and_output(real_tab, command, code, text):
    async with real_tab() as tab:
        out = await tab.run(command)
        assert (out.done, out.exit_code, out.text) == (True, code, text)
        assert len(tab.sess.end_mark_id) == 32
        assert tab.sess.end_mark_id.encode() not in tab.seen


async def test_read_ends_once_it_is_answered(real_tab):
    async with real_tab() as tab:
        out = await tab.run("read -r x; echo got", then="yes\n")
        assert out.done and out.interrupted and out.exit_code == 0 and "got" not in out.text


async def test_a_hidden_answer_stays_hidden(real_tab):
    async with real_tab() as tab:
        out = await tab.run("read -rs x; echo ${#x}", then="s3cr3t\n")
        assert out.done and out.exit_code == 0 and "s3cr3t" not in out.text


@pytest.mark.parametrize(
    "rc",
    [
        "",
        "precmd() { false }; preexec() { false }",
        "a() { false }; precmd_functions=(a $precmd_functions a); preexec_functions+=(a)",
        "setopt ksh_arrays sh_word_split no_unset warn_create_global xtrace",
        "setopt err_return; TRAPZERR() { : }; trap 'true' EXIT",
        "trap 'true' DEBUG",
        "emulate sh",
        "alias -g local=nope s=nope; alias printf=nope builtin=nope return=nope",
        "true &!",
        "job() { sleep 0.1 & }; precmd_functions+=(job); setopt no_monitor",
    ],
)
async def test_the_users_setup_keeps_working_and_so_do_the_marks(real_tab, rc):
    """The next line sees the command's ``$?``, ``$_`` and ``pipestatus``, and nothing of
    ours is printed, traced or exported."""
    probe = (
        '(exit 5)\necho "S=$?"\nfalse | true\necho "PIPE=${pipestatus[*]}"\n: word\n'
        'echo "LAST=$_"\nenv | grep -E "^(_kirocrew|_KIROCREW_ZSH|ZDOTDIR)"\necho "E=$?"\n'
        "(exit 6)"
    )
    async with real_tab(rc) as tab:
        out = await tab.run(probe)
        assert (out.done, out.exit_code) == (True, 6)
        # A DEBUG trap changes ``pipestatus`` with or without us.
        pipe = "S=5" if "DEBUG" in rc else "PIPE=1 0"
        for want in ("S=5", pipe, "LAST=word", "E=1"):
            assert want in out.text.splitlines(), (want, out.text)
        assert "_kirocrew_" not in out.text


@pytest.mark.parametrize(
    "rc,command",
    [
        ("PROMPT_EOL_MARK=", "echo first\nunset PROMPT_EOL_MARK; echo second; false"),
        ("", "unset zle_bracketed_paste\necho hi; false"),
        ("unset zle_bracketed_paste", "printf '\\e[?2004l'; echo hi; false"),
        ("", "h=($precmd_functions) precmd_functions=()\nprecmd_functions=($h); echo hi; false"),
        ("", "disable printf\nenable printf; echo hi; false"),
        ("", "exec 4>&1 >/dev/null\nexec >&4\necho hi; false"),
    ],
    ids=[
        "eol mark",
        "paste marks",
        "a child's paste marks",
        "no end hook",
        "no printf",
        "output elsewhere",
    ],
)
async def test_a_command_whose_end_cannot_be_told_ends_the_marks(real_tab, rc, command):
    async with real_tab(rc) as tab:
        await _ready(tab)
        await tab.ws.send_bytes(command.encode() + b"\necho OV''ER\n")
        await async_wait_until(lambda: b"OVER" in tab.seen)
        assert (tab.sess.run_marks, tab.sess.run_end) == (0, None)


async def test_what_the_users_hooks_print_is_no_output(real_tab):
    rc = (
        "a() { echo HOOK }; precmd() { a }; preexec() { a }; precmd_functions=(a $precmd_functions)"
    )
    async with real_tab(f"{rc}; preexec_functions+=(a)") as tab:
        out = await tab.run("echo one\nfor i in 2; do echo $i; done; (exit 3)")
        assert (out.done, out.exit_code, out.text) == (True, 3, "one\n2")


async def test_a_hook_that_puts_itself_last_at_every_prompt_costs_no_mark(real_tab):
    """As powerlevel10k's does. Neither list of hooks grows with it."""
    rc = "a() { : }; b() { preexec_functions=(${preexec_functions:#a} a) }; precmd_functions+=(b)"
    async with real_tab(rc) as tab:
        lists = "echo $precmd_functions, $preexec_functions"
        out = await tab.run(f"{lists}\n" + ":\n" * 20 + f"{lists}; (exit 3)")
        assert (out.done, out.exit_code, tab.sess.run_marks) == (True, 3, 22)
        assert out.text.splitlines() == ["_kirocrew_end b, _kirocrew_start a"] * 2


async def test_a_compiled_zshenv_alone_is_read(real_tab, tmp_path):
    (tmp_path / ".zshenv").write_text("COMPILED=yes\n", encoding="utf-8")
    subprocess.run([shutil.which("zsh"), "-fc", f"zcompile '{tmp_path}/.zshenv'"], check=True)
    (tmp_path / ".zshenv").unlink()
    async with real_tab() as tab:
        out = await tab.run("echo $COMPILED; (exit 2)")
        assert (out.exit_code, out.text) == (2, "yes")


@pytest.mark.parametrize(
    "rc",
    [
        "a() { : }; precmd_functions=(a)",
        "preexec_functions=()",
        "[[ -n $AGAIN ]] || { export AGAIN=1; exec zsh -l }",
        "disable printf",
        "PROMPT_EOL_MARK=",
        "PROMPT_EOL_MARK='\u21b5 '",
        "unsetopt prompt_sp",
    ],
    ids=[
        "precmd replaced",
        "preexec replaced",
        "exec zsh",
        "printf off",
        "no end-of-line mark",
        "own end-of-line mark",
        "no fill",
    ],
)
async def test_without_our_marks_the_prompt_decides(real_tab, rc):
    async with real_tab(rc) as tab:
        await _ready(tab)
        out = await tab.run("echo hi")
        assert (out.done, out.exit_code, tab.sess.run_marks) == (True, None, 0)


def _watch_marks(monkeypatch, note) -> None:
    take = terminal._take_end_marks

    def taken(sess, data):
        note(sess, data, None)
        data, marks = take(sess, data)
        note(sess, None, marks)
        return data, marks

    monkeypatch.setattr(terminal, "_take_end_marks", taken)


@pytest.mark.parametrize(
    "rc,command",
    [
        ("", "true &"),
        ("later() { true & }", "for i in 1; do later; done"),
        ("exec > >(cat)", "for i in 1; do echo x; done"),
        ("exec 2> >(cat)", "for i in 1; do echo x >&2; done"),
    ],
    ids=["job", "job in a function", "shell through a reader", "errors through a reader"],
)
async def test_no_end_mark_once_work_may_be_left_behind(real_tab, monkeypatch, rc, command):
    ends = []

    def note(sess, _data, marks):
        ends.extend(m for m in marks or () if m[2] and sess.run_output_from is not None)

    _watch_marks(monkeypatch, note)
    async with real_tab(rc) as tab:
        await _ready(tab)
        await tab.ws.send_bytes(command.encode() + b"\n")
        await async_wait_until(lambda: tab.sess.run_output_from is not None)
        await tab.ws.send_bytes(b"echo OV''ER\n")
        await async_wait_until(lambda: b"OVER" in tab.seen)
        assert ends == []


async def test_the_commands_text_never_goes_into_a_mark(real_tab, monkeypatch):
    """The hook that starts a command gets its text."""
    raw = bytearray()
    _watch_marks(monkeypatch, lambda _sess, data, _marks: raw.extend(data or b""))
    async with real_tab() as tab:
        await _ready(tab)
        out = await tab.run(": s3cr3t\n: s3cr3t \\\n more")
        assert (out.done, tab.sess.run_marks) == (True, 2)
        ours = [m.split(b"\x07")[0] for m in raw.split(b"\x1b]")[1:]]
        ours = [m for m in ours if m.startswith((b"133", b"697"))]
        id_ = tab.sess.end_mark_id.encode()
        start = b"133;C;aid=" + id_
        end = b"133;D;0;aid=" + id_
        said = b"697;KiroCrewEnd;" + tab.sess.end_mark_token.encode() + b";" + id_
        assert ours == [said, start, end, start, end]


async def test_a_function_that_runs_the_hooks_ends_nothing(real_tab):
    rc = 'cd() { builtin cd "$@"; for f in $precmd_functions $preexec_functions; do $f x; done }'
    async with real_tab(rc) as tab:
        out = await tab.run("cd / && sleep 0.7 && echo late && (exit 3)")
        assert (out.done, out.exit_code, out.text) == (True, 3, "late")


@pytest.mark.parametrize("where", ["unset", "set", "set in .zshenv"])
async def test_the_users_files_are_read_and_written_where_they_were(
    real_tab, tmp_path, monkeypatch, where
):
    """History, completion cache, macOS's saved sessions and compiled files. The start
    folder is one the user can write to, and still nothing lands in it."""
    ours, home = tmp_path / "ours", tmp_path
    shutil.copytree(terminal._ZSH_START_DIR, ours)
    ours.chmod(stat.S_IRWXU)
    monkeypatch.setattr(terminal, "_ZSH_START_DIR", ours)
    own = home if where == "unset" else home / "z z"
    own.mkdir(exist_ok=True)
    # As macOS's own /etc/zshrc and its Terminal do it.
    rc = (
        "READ+=(rc); HISTFILE=${ZDOTDIR:-$HOME}/.zsh_history; SAVEHIST=9; HISTSIZE=9\n"
        "setopt inc_append_history; autoload -Uz compinit && compinit -u\n"
        "mkdir -p ${ZDOTDIR:-$HOME}/.zsh_sessions; zcompile ${ZDOTDIR:-$HOME}/.zshrc\n"
    )
    move = ""
    if where == "set":
        monkeypatch.setenv("ZDOTDIR", str(own))
    elif where == "set in .zshenv":
        move = f"export ZDOTDIR='{own}'\n"
    (own if where == "set" else home).joinpath(".zshenv").write_text(
        f"READ=(env)\n{move}", encoding="utf-8"
    )
    (own / ".zprofile").write_text("READ+=(profile)\n", encoding="utf-8")
    (own / ".zlogin").write_text("READ+=(login)\n", encoding="utf-8")
    if own != home:
        (own / ".zshrc").write_text(f"PS1='P%% '\n{rc}", encoding="utf-8")
    async with real_tab(rc if own == home else "READ+=(WRONG)") as tab:
        out = await tab.run('print -r - "$READ [${ZDOTDIR-unset}]"')
        value = "unset" if where == "unset" else str(own)
        assert (out.text, out.exit_code) == (f"env profile rc login [{value}]", 0)
    made = {".zsh_history", ".zcompdump", ".zsh_sessions", ".zshrc.zwc"}
    assert made <= {p.name for p in own.iterdir()}
    assert [p.name for p in ours.iterdir()] == [".zshenv"]
    assert own == home or not made & {p.name for p in home.iterdir()}


async def test_a_tab_without_the_start_file_is_as_before(real_tab, monkeypatch, tmp_path):
    monkeypatch.setattr(terminal, "_ZSH_START_DIR", tmp_path / "gone")
    rc = 'print -r - "${ZDOTDIR-unset} ${+functions[_kirocrew_end]}" > ~/said'
    async with real_tab(rc) as tab:
        await _ready(tab)
        out = await tab.run("echo hi")
        assert (out.done, out.exit_code, tab.sess.end_mark_token) == (True, None, "")
        assert (tmp_path / "said").read_text() == "unset 0\n"


@pytest.mark.parametrize(
    "inherited,system,moved",
    [
        (None, "echo noise; echo noise >&2", False),
        ("/own folder", "", False),
        (None, "export ZDOTDIR=${ZDOTDIR:-/theirs}", True),
        (None, "export ZDOTDIR=", True),
        ("/own folder", "export ZDOTDIR=${ZDOTDIR:-/theirs}", False),
        ("/own folder", "unset ZDOTDIR", True),
        (None, "exit 0", True),
    ],
)
async def test_zsh_is_asked_whether_the_system_chooses_the_folder(
    real_tab, tmp_path, inherited, system, moved
):
    """A wrapper does before zsh starts what a system file does while it does."""
    shell = tmp_path / "zsh-wrapped"
    shell.write_text(f'#!/bin/sh\nenv >env; pwd >cwd\n{system}\nexec zsh "$@"\n')
    shell.chmod(0o755)
    env = {**os.environ, "KEEP": "this"} | ({} if inherited is None else {"ZDOTDIR": inherited})
    at = tmp_path / "at"
    at.mkdir()
    assert await asyncio.to_thread(terminal._moves_zdotdir, str(shell), env, str(at)) is moved
    assert Path((at / "cwd").read_text().strip()).samefile(at)
    assert "KEEP=this" in (at / "env").read_text()
    assert "KIROCREW_ZSH" not in (at / "env").read_text()


async def test_a_system_start_file_that_hangs_costs_the_marks_and_is_killed(
    real_tab, tmp_path, monkeypatch
):
    monkeypatch.setattr(terminal, "_PROBE_SECONDS", 1)
    shell = tmp_path / "zsh-wrapped"
    shell.write_text(f"#!/bin/sh\nsleep 600 &\necho $! >'{tmp_path}/pid'\nwait\n")
    shell.chmod(0o755)
    env = dict(os.environ)
    assert await asyncio.to_thread(terminal._moves_zdotdir, str(shell), env, str(tmp_path))
    pid = int((tmp_path / "pid").read_text())
    pids = terminal.platform_compat
    await async_wait_until(lambda: not pids.pid_exists(pid) or pids.pid_is_zombie(pid))
    assert await asyncio.to_thread(
        terminal._moves_zdotdir, str(tmp_path / "no"), env, str(tmp_path)
    )


async def test_the_start_files_are_not_read_on_the_event_loop(real_tab, monkeypatch):
    look, seen = terminal._moves_zdotdir, []
    monkeypatch.setattr(
        terminal, "_moves_zdotdir", lambda *a: seen.append(threading.get_ident()) or look(*a)
    )
    async with real_tab():
        assert seen and threading.get_ident() not in seen


async def test_no_program_of_the_users_path_runs(real_tab, tmp_path, monkeypatch):
    """Neither when the tab opens nor at a prompt."""
    bin_dir, ran = tmp_path / "bin", tmp_path / "ran"
    bin_dir.mkdir()
    for name in ("od", "xxd", "printf", "print", "builtin", "emulate", "sysread"):
        fake = bin_dir / name
        fake.write_text(f"#!/bin/sh\necho {name} >> '{ran}'\n", encoding="utf-8")
        fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    async with real_tab(f"path=('{bin_dir}' $path)") as tab:
        out = await tab.run("for i in 1; do echo $i; done; (exit 4)")
        assert (out.done, out.exit_code) == (True, 4)
        assert not ran.exists(), ran.read_text()


async def test_a_nested_shell_inherits_nothing(real_tab):
    async with real_tab() as tab:
        inner = "zsh -c 'print ${+functions[_kirocrew_end]} ${+_KIROCREW_ZSH} ${+ZDOTDIR}'"
        out = await tab.run(inner + "; (exit 9)")
        assert (out.done, out.exit_code, out.text) == (True, 9, "0 0 0")


@pytest.mark.skipif(not hasattr(signal, "SIGSTOP"), reason="no SIGSTOP")
async def test_a_command_stopped_from_elsewhere_has_not_ended(real_tab):
    async with real_tab() as tab:
        sess = tab.sess
        await tab.ws.send_bytes(b"sh -c 'kill -STOP $$; echo LA''TER'\n")
        await async_wait_until(lambda: sess.run_suspended)
        assert (sess.run_end, sess.run_lines, b"LATER" in tab.seen) == (None, 0, False)
        await tab.ws.send_bytes(b"kill -KILL %1\n")
        await async_wait_until(lambda: b"killed" in tab.seen)


async def test_a_slow_browser_does_not_end_a_block_half_way(real_tab, monkeypatch):
    async with real_tab() as tab:
        await _ready(tab)
        sess, held = tab.sess, threading.Event()
        send, write = web.WebSocketResponse.send_bytes, terminal._write_all

        async def slow(ws, data, *args, **kw):
            if sess.run_marks == 1 and not held.is_set():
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
        command = "echo a\nsleep 2; echo b; (exit 5)"
        await tab.ws.send_bytes(command.encode() + b"\n")
        await async_wait_until(lambda: sess.run_output_from is not None)
        out = await finished(
            tro.collect(sess, command=command, still_running=lambda _: True), "the block"
        )
        assert (out.done, out.exit_code, out.text) == (True, 5, "a\nb")


async def test_a_command_typed_before_the_start_files_are_done_is_marked(real_tab, monkeypatch):
    marks = []
    _watch_marks(monkeypatch, lambda _sess, _data, found: marks.extend(found or ()))
    async with real_tab("sleep 1") as tab:
        out = await tab.run("for i in 1; do echo EA''RLY; done; (exit 5)")
        assert (out.done, out.exit_code, out.text) == (True, 5, "EARLY")
        await tab.ws.send_bytes(b"echo NE''XT; (exit 6)\n")
        await async_wait_until(lambda: marks[-1][1:] == (6, True))
