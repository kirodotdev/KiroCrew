"""What the dock terminal's own Bash says at its prompt: that it is ready, and that a
command has ended. How that end is read is shared with zsh (``terminal_zsh_prompt``).

A login Bash runs an inherited ``PROMPT_COMMAND`` after its profile files and before
every prompt. :func:`_bash_ready_env` builds that environment. The first run makes an id
only this shell knows, says it once, and prints the readiness marker; every later one
prints an end mark, OSC 133 ``D`` with the last command's exit status and that id.
:func:`_take_end_marks` takes all of it but the readiness marker out of the output as it
is read, so the id reaches no client, no scrollback and no chat, and
:func:`_note_end_mark` keeps what a run needs of the marks.

An owner of :mod:`kiro_crew.dashboard.handlers.terminal`: callers and tests import and
patch these names through that facade.
"""

from __future__ import annotations

import os
import re
import signal
import uuid
from typing import TYPE_CHECKING

from kiro_crew.dashboard.handlers.terminal_session import run_editor_open
from kiro_crew.dashboard.handlers.terminal_shell import _is_bash_shell
from kiro_crew.dashboard.handlers.terminal_zsh_prompt import (
    _ZSH_MARK,
    _zsh_copies,
    _zsh_output,
    _zsh_start_env,
    is_zsh,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.terminal_session import _TerminalSession

#: Holds the code the prompt line runs: the setup at first, then the end mark's function.
_PROMPT_CODE_VAR = "_KIROCREW_PROMPT"
#: Matches ``PROMPT_COMMAND`` when something other than a new line or ``;`` is right behind
#: our line. It may be chained to it (``&& history -a``) and must run after a failed
#: command too: there our line leaves 0, and there are no marks.
_CHAINED = r"*3\>\&2\ 2\>/dev/null[[:blank:]\&\|]*"
#: Hands ``$?`` on where no function of ours does.
_HAND_ON = f"case $PROMPT_COMMAND in {_CHAINED}) ;; *) (builtin exit $?);; esac"
#: Our line in ``PROMPT_COMMAND``. It stays there. A nested shell that inherits it finds
#: the variable unset and only hands ``$?`` on. The redirection keeps it silent under
#: ``set -x``; 3 is the shell's own error output, for the check below. Before ``&&``,
#: inside the ``eval`` and after it, a status that is not 0 fires no ``ERR`` trap and ends
#: no ``set -e`` shell, and it is still what the line leaves for whatever follows it,
#: unless it is ``_CHAINED``.
_PROMPT_LINE = (
    f'{{ builtin eval "${{{_PROMPT_CODE_VAR}-' + _HAND_ON.replace("$", r"\$") + '} && builtin :"'
    " && builtin :; } 3>&2 2>/dev/null"
)

#: Bash 3.2 (macOS) must parse this. ``od`` is the only program it runs, from the system's
#: own folders (``command -p``) and never the user's ``PATH``, whose hits an older Bash
#: keeps in its table (``hash -r``, in the ``$(...)`` alone). ``%(line)s`` holds no single
#: quote. The marks go to the terminal itself. None is written from inside a function, which
#: may run ``$PROMPT_COMMAND`` half way through a command; starship's own runs it at the
#: prompt. None is written while something the shell started may still run or print: since
#: the tab was ready ``$!`` changed, or the shell's output or errors do not go to the
#: terminal (``exec > >(tee log)``). Nor where the user would notice how: a ``RETURN`` trap
#: that functions inherit (``set -T``), and a trace sent to a file of its own
#: (``BASH_XTRACEFD``). Before Bash 5.1 only element zero of ``PROMPT_COMMAND`` runs, so
#: there our line leaves an array to the profile that made it, and what was inherited with
#: it in place.
_PROMPT_SETUP = r"""_kirocrew_end() {
if [[ "${PROMPT_COMMAND-}" == %(chained)s ]]; then builtin return 0; fi
case "${#FUNCNAME[@]}${FUNCNAME[1]-}" in 1|2starship_precmd) ;; *) builtin return "$1";; esac
builtin local _kirocrew_s="$1" _kirocrew_r="$1" _kirocrew_j || builtin return "$1"
if [[ "${PROMPT_COMMAND-}" != '%(line)s'* ]]; then
_kirocrew_r=${STARSHIP_CMD_STATUS-${__bp_last_ret_value-}}
fi
case $- in *u*) builtin set +u; _kirocrew_j=$!; builtin set -u;; *) _kirocrew_j=$!;; esac
if [[ "$_kirocrew_j" != "$_kirocrew_job" || ! -t 1 || ! -t 3 ]]; then builtin return "$1"; fi
builtin printf '\033]133;D;%%s;aid=%%s\007' "$_kirocrew_r" "$_kirocrew_id" >/dev/tty
builtin return "$_kirocrew_s"
}
case $- in *u*) builtin set +u; _kirocrew_job=$!; builtin set -u;; *) _kirocrew_job=$!;; esac
%(var)s='%(hand_on)s'
if [[ -z "${BASH_XTRACEFD-}" ]] &&
_kirocrew_id=$(builtin hash -r && builtin command -p od -An -v -N16 -tx1 /dev/urandom) &&
_kirocrew_id=${_kirocrew_id//[!0-9a-f]/} && [[ ${#_kirocrew_id} == 32 ]] &&
builtin printf '\033]697;KiroCrewEnd;%(token)s;%%s\007' "$_kirocrew_id" >/dev/tty
then %(var)s='case $-${BASH_XTRACEFD+F} in *T*|*x*F) %(hand_on)s && builtin :;; *) _kirocrew_end "$?" && builtin :;; esac'
fi
builtin export -n %(var)s _kirocrew_job _kirocrew_id
builtin export -fn _kirocrew_end
if [[ -z "${PROMPT_COMMAND[1]+x}" ]]; then
if [[ "${PROMPT_COMMAND-}" == '%(line)s' ]]; then builtin export -n PROMPT_COMMAND; fi
elif (( BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] < 501 )); then
if [[ "${PROMPT_COMMAND-}" == '%(line)s' ]]; then PROMPT_COMMAND=("${PROMPT_COMMAND[@]:1}")
else PROMPT_COMMAND=${PROMPT_COMMAND#'%(line)s'$'\n'}; fi
fi
builtin printf '\033]697;KiroCrewReady;%(token)s\007'"""


def _bash_ready_env(token: str) -> dict[str, str]:
    """Environment that makes a real login Bash report readiness, then each command's end.

    Bash reads an ``--init-file`` only when it is *not* a login shell, so this cannot
    ride an injected rc file without giving up ``-l``, and that breaks the profile
    chain: ``shopt -q login_shell`` is then false, so every profile stanza guarded on
    login-ness silently no-ops and the user's environment never loads.

    A profile that APPENDS to ``PROMPT_COMMAND`` keeps our line in front, as text or as
    element zero of an array (Bash 5.1+; systemd's ``/etc/profile.d`` does it on every
    login shell). What follows it in the same text still sees the command's ``$?``, but
    not its ``PIPESTATUS``. A tool that runs our line after its own code (starship,
    bash-preexec) can have changed ``$?`` by then, so the mark carries the status that
    tool kept, or none. A profile that ASSIGNS it drops our line, and the readiness
    marker with it: that session's barrier never opens and the client's bounded timeout
    reports the failure without writing. That is deliberate. Releasing on inferred
    progress instead risks handing a queued command to a profile that still reads input.
    When it is assigned later, the marks stop and ``terminal_run_output`` falls back to
    what the terminal shows.

    One case is NOT fail-closed: a profile that installs its own hook only when the
    variable looks unset (``[ -z "$PROMPT_COMMAND" ]``, as the RHEL-family
    ``/etc/bashrc`` does for its terminal title) sees our line and skips its own. Every
    carrier a login shell inherits is visible to the profile chain, and those that are
    not (``BASH_ENV``, ``ENV``, ``INPUTRC``) do not run after it.

    A ``PROMPT_COMMAND`` exported into the gateway's own environment is kept verbatim
    after ours: ``history -a`` there is what keeps concurrent shells from overwriting
    each other's history. The variable stays exported for it, and for a profile's
    addition; our line in it holds no id.

    The shell makes the id itself, so it is in no environment, not even ``/proc``'s; the
    setup unexports what ``set -a`` could have exported. Without ``od`` or a controlling
    terminal there are no marks. Bash itself restores ``$?``, ``$_`` and ``PIPESTATUS``
    for the prompt.
    """
    # A gateway started from a dock tab inherits our line with what follows it: that text
    # is kept whole. A second line of ours would mark twice.
    inherited = os.environ.get("PROMPT_COMMAND") or ""
    if _PROMPT_LINE not in inherited:
        inherited = f"{_PROMPT_LINE}\n{inherited}" if inherited.strip() else _PROMPT_LINE
    return {
        _PROMPT_CODE_VAR: _PROMPT_SETUP
        % {
            "token": token,
            "line": _PROMPT_LINE,
            "var": _PROMPT_CODE_VAR,
            "chained": _CHAINED,
            "hand_on": _HAND_ON,
        },
        # Blankness is tested on a stripped copy, but the value carried is the raw one:
        # trailing whitespace can be escaped, and stripping it changes the command.
        "PROMPT_COMMAND": inherited,
    }


def _mark_ends(shell: str, env: dict[str, str]) -> tuple[str, bytes | None]:
    """Set up *env* so that the dock's own *shell* marks each command's end.

    Returns the tab's token ("" for a shell that marks nothing) and the readiness marker to
    wait for, which only Bash writes.
    """
    token = uuid.uuid4().hex
    if _is_bash_shell(shell):
        env.update(_bash_ready_env(token))
        return token, f"\x1b]697;KiroCrewReady;{token}\x07".encode("ascii")
    start = _zsh_start_env(token, env) if is_zsh(shell) else {}
    env.update(start)
    return (token if start else ""), None


#: Longer than anything taken out, so a held tail that is none of it is let go.
_END_MARK_MAX = 100
#: Bash's end mark: (status, id).
_BASH_MARK = re.compile(rb"\x1b\]133;D;(\d{0,3});aid=([0-9a-f]{32})\x07")


def _take_end_marks(
    sess: _TerminalSession, data: bytes
) -> tuple[bytes, list[tuple[int, int | None, int, int | None]]]:
    """*data* without this tab's marks, and each one's (offset in it, exit status if known,
    lines it ends, length of zsh's end-of-line mark). A start mark, which only zsh writes,
    ends none.

    The shell says its id once, just before it is ready (zsh: before anything else), and
    that is taken out too. What is
    split over two reads is held back until the rest arrives, so the client may get the
    start of an escape sequence one read later (:func:`_give_back_held` at the end).
    """
    if not sess.end_mark_token:
        return data, []
    data, sess.end_mark_held = sess.end_mark_held + data, b""
    said_head = b"\x1b]697;KiroCrewEnd;" + sess.end_mark_token.encode("ascii") + b";"
    # Where readiness begins in *data*; before it when its start came in an earlier read.
    marker, probe = sess.ready_marker, bytes(sess.ready_probe)
    found = (probe + data).find(marker) if marker else -1
    zsh = is_zsh(sess.shell)
    for said in re.finditer(re.escape(said_head) + rb"([0-9a-f]{32})\x07", data):
        data = data.replace(said[0], b"")
        late = sess.shell_ready or 0 <= found < len(probe) + said.start()
        if sess.end_mark_said if zsh else late:
            # The shell says it once, just before it is ready. A second word, or one that
            # comes later, is another's: no mark can be trusted, so none is.
            sess.end_mark_id, sess.run_end = "", None
            sess.run_lines = sess.run_marks = 0
        else:
            sess.end_mark_id, sess.end_mark_said = said[1].decode("ascii"), True
    out, marks = bytearray(), []
    at = 0
    # One whose id is not trusted is taken out too, and counts for nothing.
    for mark in (_ZSH_MARK if zsh else _BASH_MARK).finditer(data):
        out += data[at : mark.start()]
        at = mark.end()
        if mark[2].decode("ascii") == sess.end_mark_id:
            lines = int(mark[3] or 0) if zsh else 1
            eol = int(mark[4]) if zsh and mark[4] else None
            marks.append((len(out), int(mark[1]) if mark[1] else None, lines, eol))
    heads = (b"\x1b]133;D;", said_head) + ((b"\x1b]133;C;",) if zsh else ())
    return bytes(out + _hold_back(sess, data[at:], *heads)), marks


def _hold_back(sess: _TerminalSession, data: bytes, *heads: bytes) -> bytes:
    """*data* without an unfinished sequence that begins as one of *heads*, kept for the
    next read."""
    esc = data.rfind(b"\x1b")
    tail = data[esc:] if esc >= 0 else b""
    begins = any(tail.startswith(head[: len(tail)]) for head in heads)
    if not tail or not begins or b"\x07" in tail or len(tail) >= _END_MARK_MAX:
        return data
    sess.end_mark_held = tail
    return data[:esc]


def _give_back_held(sess: _TerminalSession) -> bytes:
    """What was held back, once the shell writes no more: it was no mark."""
    held, sess.end_mark_held, sess.end_mark_token = sess.end_mark_held, b"", ""
    return held


#: What a shell says of a job that was stopped, not ended (their numbers differ on macOS).
_STOPPED = {
    128 + getattr(signal, name)
    for name in ("SIGSTOP", "SIGTSTP", "SIGTTIN", "SIGTTOU")
    if hasattr(signal, name)
}


def _note_end_mark(
    sess: _TerminalSession,
    at: int,
    status: int | None,
    said: bytes,
    lines: int = 1,
    eol: int | None = None,
) -> None:
    """Keep the end mark at output offset *at* for the tab's run, with the output held by
    then: the scrollback, and *said*, which is not in it yet. A prompt hook that prints a
    lot could push that out before it is read.

    Bash writes one mark for each complete command, a blank or comment line included,
    so a run of N lines never writes more than N; a later one is another command's. zsh
    writes one for a command of several *lines*, too. `!!` can bring back more lines than
    were typed, so no more are counted than its editor has taken. When the editor does not
    say so (no paste marks), each mark counts as one line, as in Bash.
    """
    sess.run_took_line = False
    if status in _STOPPED and (sess.run_end is None or sess.run_marks < sess.run_lines):
        # Stopped from elsewhere (`kill -STOP`), as after Ctrl-Z. A command that really
        # exits with that code only starts no turn. Also when no mark is counted for the
        # run, or typing has ended the count: the prompt must not end it.
        sess.run_suspended = True
    if sess.run_marks >= sess.run_lines:
        return
    if sess.run_suspended:
        # Ctrl-Z may have left the command suspended, whatever the line's status is
        # (`x; echo` goes on to the echo), and no later mark is surely its own.
        sess.run_end, sess.run_lines = None, 0
        return
    zsh = is_zsh(sess.shell)
    if zsh and sess.run_output_accepted:
        sess.run_marks = min(sess.run_marks + lines, sess.run_lines_taken)
    else:
        sess.run_marks += 1
    kept = _zsh_output(sess, at, said, eol) if zsh else bytes(sess.scrollback + said)
    sess.run_end = (at, status, kept)


#: What may leave something running or printing after the command: a lone ``&``, or a
#: process substitution (``> >(tee log)``, ``<(x)``). Searched for in the whole
#: text, quotes included.
_LEAVES_WORK = re.compile(rb"[<>]\(|(?<![&<>|])&(?![&>])")


def lines_to_mark(data: bytes, *, zsh: bool = False) -> int:
    """How many end marks a run sent as *data* waits for: one for each line.

    0 for a command that may leave work behind: the end of its line is not the end of
    its output, so our marks count for nothing and what the terminal shows decides.
    A shell takes a line at CR and at LF, so CRLF is two, the second blank.
    """
    if _LEAVES_WORK.search(data) or (zsh and _zsh_copies(data)):
        return 0
    return data.count(b"\r") + data.count(b"\n")


def run_marked_end(sess: _TerminalSession, *, quiet: bool) -> bool:
    """Whether the tab's own end marks say that the run is over.

    One mark for each line sent: every line is done. Fewer, as for a loop over several
    lines: only once the line editor has taken every line, reads a new one after the last
    mark and has taken none since (its paste marks say so, Bash 5.1+ and zsh), the output is
    *quiet*, and the reader is not held up with more of it unread.
    """
    if sess.run_end is None:
        return False
    if sess.run_marks >= sess.run_lines:
        return True
    if sess.output_busy or sess.run_lines_taken < sess.run_lines:
        return False
    return quiet and sess.run_editor_reading and not sess.run_took_line


def _settle_run_end(sess: _TerminalSession, data: bytes) -> None:
    """The user types *data* into the tab: may later marks still be the run's?

    Typed while a command runs, it is that command's answer or a line for later, so the
    next mark is still the run's. That says nothing of the last of several lines. Typed
    while the shell's line editor reads, it is most likely a command of its own: Bash can
    be back there with no mark (``!x``: event not found). A run that is not over by then
    is never ended by a mark, so no later command stands in for it.
    """
    if sess.run_marks >= sess.run_lines:
        return
    reading = run_editor_open(sess)
    if reading and run_marked_end(sess, quiet=True):
        sess.run_lines = sess.run_marks
    elif reading or (sess.run_lines > 1 and (b"\r" in data or b"\n" in data)):
        sess.run_end, sess.run_lines = None, 0
